/*
 * _symbiolink.pyd - the parts of SymbioLink that Python cannot reach.
 *
 *   screen_size()        -> (width, height) from HAL, else the WS screen device
 *   capture(image)       -> 0 or a negative Symbian error code
 *                           Copies the whole screen into a PyS60
 *                           graphics.Image (the CFbsBitmap behind it).
 *   device_facts()       -> dict: display_w, display_h, machine_uid, ram_free,
 *                           screen_mode, capabilities (list of names)
 *   capabilities()       -> tuple of capability names this process actually holds
 *   inject_key(scan, action) -> 0 or a negative Symbian error code
 *                           RWsSession::SimulateRawEvent with the scan code:
 *                           action 0 = down+up, 1 = down, 2 = up. Needs SwEvent
 *                           (same pattern as RetroCamKey / RetroKeyTest, which
 *                           run on this phone).
 *   send_char(code)      -> 0 or error: RWsSession::SimulateKeyEvent with
 *                           iCode = code (for typing text into editors).
 *
 * adb-style package/app/process control (0.5.0). UIDs and SIDs cross the
 * boundary as 8-digit hex strings ("e7a3d601"): values above 0x7fffffff would
 * be long ints in Python 2.2.
 *   install(path, drive, overwrite) -> 0 or error. SwiUI::RSWInstSilentLauncher
 *                           (loaded by ordinal from swinstcli.dll, see DoSwi)
 *                           ::SilentInstall with TInstallOptions: upgrade,
 *                           untrusted, capabilities, overwrite, kill app all
 *                           EPolicyAllowed, OCSP off, drive 'C'/'E'. Needs
 *                           TrustedUI. Synchronous: blocks the caller.
 *   uninstall(uidhex)    -> 0 or error. RSWInstSilentLauncher::SilentUninstall
 *                           (TUninstallOptions kill app + break dependency).
 *   apps()               -> list of (uidhex, caption, full exe path) from
 *                           RApaLsSession::GetAllApps/GetNextApp.
 *   start_app(uidhex)    -> 0 or error. RApaLsSession::GetAppInfo + StartApp
 *                           with a CApaCommandLine (EApaCommandRun); falls
 *                           back to RProcess::Create on the exe path.
 *   procs()              -> list of (full name, sidhex, priority, exit type,
 *                           is_self) via TFindProcess.
 *   kill_proc(fullname)  -> 0 or error. RProcess::Open + Kill(KErrNone).
 *                           Another process needs PowerMgmt.
 *   uptime_s()           -> seconds since boot (User::NTickCount x
 *                           HAL ENanoTickPeriod), for the boot-start check.
 *
 * Why native: PyS60 can screenshot (graphics.screenshot()) but gives no control
 * over the pixel format or the cost, and it cannot report capabilities at all.
 * CWsScreenDevice::CopyScreenToBitmap has no capability requirement in the
 * S60 9.3 platform security tables, so this works in a normally signed app.
 *
 * The bitmap handle comes from the Image's _bitmapapi attribute, the same route
 * tgvdisp.pyd uses in RetroTele (that code has run on this phone).
 *
 * Everything runs on the Python thread (the app's main thread), which has an
 * active scheduler; the WS session is created once and reused.
 */

#include <e32std.h>
#include <e32base.h>
#include <e32capability.h>
#include <fbs.h>
#include <w32std.h>
#include <hal.h>
#include <e32event.h>
#include <apgcli.h>
#include <apacmdln.h>
#include <apaid.h>
#include "swisilent.h"

#include "Python.h"

static RWsSession gWs;
static CWsScreenDevice* gScreen = NULL;
static TBool gWsOpen = EFalse;

/* --------------------------------------------------------------- helpers */

static CFbsBitmap* AsBitmap(PyObject* obj)
{
    PyObject* f = PyObject_GetAttrString(obj, (char*)"_bitmapapi");
    if (!f) { PyErr_Clear(); return NULL; }
    PyObject* c = NULL;
    if (PyCallable_Check(f)) c = PyObject_CallObject(f, NULL);
    Py_DECREF(f);
    if (!c) { PyErr_Clear(); return NULL; }
    CFbsBitmap* bm = NULL;
    if (PyCObject_Check(c)) bm = (CFbsBitmap*)PyCObject_AsVoidPtr(c);
    Py_DECREF(c);
    return bm;
}

static TInt OpenScreen()
{
    if (gWsOpen) return KErrNone;
    TInt e = gWs.Connect();
    if (e != KErrNone) return e;
    gScreen = new CWsScreenDevice(gWs);
    if (!gScreen) { gWs.Close(); return KErrNoMemory; }
    e = gScreen->Construct();
    if (e != KErrNone) { delete gScreen; gScreen = NULL; gWs.Close(); return e; }
    gWsOpen = ETrue;
    return KErrNone;
}

static TInt DoCapture(CFbsBitmap* aBitmap)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return e;
    e = gScreen->CopyScreenToBitmap(aBitmap);
    gWs.Flush();
    return e;
}

static const char* KCapNames[] = {
    "TCB", "CommDD", "PowerMgmt", "MultimediaDD", "ReadDeviceData",
    "WriteDeviceData", "DRM", "TrustedUI", "ProtServ", "DiskAdmin",
    "NetworkControl", "AllFiles", "SwEvent", "NetworkServices",
    "LocalServices", "ReadUserData", "WriteUserData", "Location",
    "SurroundingsDD", "UserEnvironment"
};

static const TCapability KCapIds[] = {
    ECapabilityTCB, ECapabilityCommDD, ECapabilityPowerMgmt,
    ECapabilityMultimediaDD, ECapabilityReadDeviceData,
    ECapabilityWriteDeviceData, ECapabilityDRM, ECapabilityTrustedUI,
    ECapabilityProtServ, ECapabilityDiskAdmin, ECapabilityNetworkControl,
    ECapabilityAllFiles, ECapabilitySwEvent, ECapabilityNetworkServices,
    ECapabilityLocalServices, ECapabilityReadUserData,
    ECapabilityWriteUserData, ECapabilityLocation, ECapabilitySurroundingsDD,
    ECapabilityUserEnvironment
};

static const TInt KCapCount = sizeof(KCapIds) / sizeof(KCapIds[0]);

/* Fills aNames with the capability names the current process holds. */
static TInt CollectCaps(TBool* aHeld)
{
    RProcess proc;
    TInt e = proc.Open(proc.Id());
    if (e != KErrNone) return e;
    for (TInt i = 0; i < KCapCount; i++)
        aHeld[i] = proc.HasCapability(KCapIds[i]);
    proc.Close();
    return KErrNone;
}

static TInt DoInjectKey(TInt aScan, TInt aAction)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return e;
    TRawEvent ev;
    if (aAction == 0 || aAction == 1) {
        ev.Set(TRawEvent::EKeyDown, aScan);
        gWs.SimulateRawEvent(ev);
    }
    if (aAction == 0 || aAction == 2) {
        ev.Set(TRawEvent::EKeyUp, aScan);
        gWs.SimulateRawEvent(ev);
    }
    gWs.Flush();
    return KErrNone;
}

static TInt DoSendChar(TInt aCode)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return e;
    TKeyEvent key;
    key.iCode = (TUint)aCode;
    key.iScanCode = 0;
    key.iModifiers = 0;
    key.iRepeats = 0;
    gWs.SimulateKeyEvent(key);
    gWs.Flush();
    return KErrNone;
}

/* ----------------------------------------------------------- python API */

static PyObject* sl_inject_key(PyObject*, PyObject* args)
{
    int scan = 0, action = 0;
    if (!PyArg_ParseTuple(args, "i|i", &scan, &action)) return NULL;
    if (scan <= 0 || scan > 0xFFFF || action < 0 || action > 2)
        return Py_BuildValue("i", (int)KErrArgument);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoInjectKey(scan, action));
    delete tc;
    if (trapped != KErrNone) res = trapped;
    return Py_BuildValue("i", (int)res);
}

static PyObject* sl_send_char(PyObject*, PyObject* args)
{
    int code = 0;
    if (!PyArg_ParseTuple(args, "i", &code)) return NULL;
    if (code <= 0 || code > 0xFFFF) return Py_BuildValue("i", (int)KErrArgument);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoSendChar(code));
    delete tc;
    if (trapped != KErrNone) res = trapped;
    return Py_BuildValue("i", (int)res);
}


static PyObject* sl_screen_size(PyObject*, PyObject*)
{
    TInt w = 0, h = 0;
    TInt e = HAL::Get(HALData::EDisplayXPixels, w);
    if (e != KErrNone || w <= 0) w = 0;
    e = HAL::Get(HALData::EDisplayYPixels, h);
    if (e != KErrNone || h <= 0) h = 0;
    if (w == 0 || h == 0) {
        TInt err;
        CTrapCleanup* tc = CTrapCleanup::New();
        TRAP(err, {
            if (OpenScreen() == KErrNone) {
                TSize size = gScreen->SizeInPixels();
                w = size.iWidth;
                h = size.iHeight;
            }
        })
        delete tc;
    }
    return Py_BuildValue("(ii)", (int)w, (int)h);
}

static PyObject* sl_capture(PyObject*, PyObject* args)
{
    PyObject* image = NULL;
    if (!PyArg_ParseTuple(args, "O", &image)) return NULL;
    CFbsBitmap* bitmap = AsBitmap(image);
    if (!bitmap) return Py_BuildValue("i", (int)KErrArgument);

    TInt captured = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, captured = DoCapture(bitmap));
    delete tc;
    if (trapped != KErrNone) return Py_BuildValue("i", (int)trapped);
    return Py_BuildValue("i", (int)captured);
}

static PyObject* sl_capabilities(PyObject*, PyObject*)
{
    TBool held[32];
    TInt e = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, e = CollectCaps(held));
    delete tc;
    if (trapped != KErrNone || e != KErrNone)
        return Py_BuildValue("()");

    PyObject* out = PyList_New(0);
    if (!out) return NULL;
    for (TInt i = 0; i < KCapCount; i++) {
        if (!held[i]) continue;
        PyObject* name = PyString_FromString(KCapNames[i]);
        if (!name) continue;
        PyList_Append(out, name);
        Py_DECREF(name);
    }
    PyObject* tuple = PyList_AsTuple(out);
    Py_DECREF(out);
    return tuple;
}

static PyObject* sl_device_facts(PyObject*, PyObject*)
{
    TInt w = 0, h = 0, uid = 0, ramFree = 0, mode = -1;
    HAL::Get(HALData::EDisplayXPixels, w);
    HAL::Get(HALData::EDisplayYPixels, h);
    HAL::Get(HALData::EMachineUid, uid);
    HAL::Get(HALData::EMemoryRAMFree, ramFree);

    TInt err;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAP(err, {
        if (OpenScreen() == KErrNone) {
            if (w <= 0 || h <= 0) {
                TSize size = gScreen->SizeInPixels();
                w = size.iWidth;
                h = size.iHeight;
            }
            mode = (TInt)gScreen->DisplayMode();
        }
    })
    delete tc;

    PyObject* facts = PyDict_New();
    if (!facts) return NULL;
    PyObject* v;
    v = PyInt_FromLong(w);            PyDict_SetItemString(facts, "display_w", v); Py_DECREF(v);
    v = PyInt_FromLong(h);            PyDict_SetItemString(facts, "display_h", v); Py_DECREF(v);
    v = PyInt_FromLong(ramFree);      PyDict_SetItemString(facts, "ram_free", v);  Py_DECREF(v);
    v = PyInt_FromLong(mode);         PyDict_SetItemString(facts, "screen_mode", v); Py_DECREF(v);
    char uidText[16];
    TPtr8 uidBuf((TUint8*)uidText, 0, sizeof(uidText));
    uidBuf.Format(_L8("0x%08x"), (TUint)uid);
    v = PyString_FromString(uidText);
    PyDict_SetItemString(facts, "machine_uid", v);
    Py_DECREF(v);

    PyObject* caps = sl_capabilities(NULL, NULL);
    if (caps) {
        PyDict_SetItemString(facts, "capabilities", caps);
        Py_DECREF(caps);
    }
    return facts;
}

// crc32(data) -> (hi16, lo16). Same IEEE CRC as zlib.crc32; split in two
// halves because Python 2.2 on the phone has no cheap 32-bit unsigned ints.
static TUint32 sl_crc_table[256];
static TBool sl_crc_ready = EFalse;

static PyObject* sl_crc32(PyObject*, PyObject* args)
{
    const unsigned char* data = NULL;
    int len = 0;
    if (!PyArg_ParseTuple(args, "s#", &data, &len))
        return NULL;
    if (!sl_crc_ready) {
        for (TUint32 n = 0; n < 256; n++) {
            TUint32 c = n;
            for (int k = 0; k < 8; k++)
                c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            sl_crc_table[n] = c;
        }
        sl_crc_ready = ETrue;
    }
    TUint32 crc = 0xFFFFFFFFu;
    for (int i = 0; i < len; i++)
        crc = sl_crc_table[(crc ^ data[i]) & 0xFF] ^ (crc >> 8);
    crc ^= 0xFFFFFFFFu;
    return Py_BuildValue("(ii)", (int)(crc >> 16), (int)(crc & 0xFFFF));
}

// is_foreground() -> 1 if the focused window group belongs to this process,
// 0 if not, negative Symbian error. Used so the End key only takes the
// "menu first" detour when End would close the bridge itself.
static PyObject* sl_is_foreground(PyObject*, PyObject*)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    TInt wg = gWs.GetFocusWindowGroup();
    if (wg <= 0) return Py_BuildValue("i", (int)KErrNotFound);
    TThreadId tid;
    e = gWs.GetWindowGroupClientThreadId(wg, tid);
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    RThread t;
    e = t.Open(tid);
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    RProcess p;
    e = t.Process(p);
    t.Close();
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    TBool mine = (p.Id() == RProcess().Id());
    p.Close();
    return Py_BuildValue("i", mine ? 1 : 0);
}

/* ------------------------------------------------- packages, apps, procs */

static PyObject* ToUnicode(const TDesC& aDes)
{
    return Py_BuildValue("u#", (Py_UNICODE*)aDes.Ptr(), aDes.Length());
}

static PyObject* HexText(TUint aValue)
{
    char text[12];
    TPtr8 buf((TUint8*)text, 0, sizeof(text) - 1);
    buf.Format(_L8("%08x"), aValue);
    text[buf.Length()] = 0;
    return PyString_FromString(text);
}

static TInt ParseHex(const char* aText, TUint& aOut)
{
    TPtrC8 p((const TUint8*)aText, User::StringLength((const TUint8*)aText));
    if (p.Length() > 2 && p[0] == '0' && (p[1] == 'x' || p[1] == 'X'))
        p.Set(p.Mid(2));
    if (p.Length() == 0 || p.Length() > 8) return KErrArgument;
    TLex8 lex(p);
    TInt e = lex.Val(aOut, EHex);
    if (e != KErrNone || !lex.Eos()) return KErrArgument;
    return KErrNone;
}

static TInt DoInstall(const TDesC& aPath, TChar aDrive, TBool aOverwrite)
{
    return SwiSilentInstall(aPath, aDrive, aOverwrite);   // common/swisilent.cpp
}

static TInt DoUninstall(TUint aUid)
{
    return SwiSilentUninstall(aUid);
}

static PyObject* sl_install(PyObject*, PyObject* args)
{
    Py_UNICODE* path = NULL;
    int len = 0;
    char* drive = NULL;
    int overwrite = 1;
    if (!PyArg_ParseTuple(args, "u#s|i", &path, &len, &drive, &overwrite)) return NULL;
    TChar d = (drive && drive[0]) ? TChar(drive[0]) : TChar('C');
    d.UpperCase();
    if (len <= 0 || len > KMaxFileName || !(d == 'C' || d == 'E'))
        return Py_BuildValue("i", (int)KErrArgument);
    TPtrC p((const TUint16*)path, len);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoInstall(p, d, (TBool)(overwrite != 0)));
    if (trapped != KErrNone) res = trapped;
    delete tc;
    return Py_BuildValue("i", (int)res);
}

static PyObject* sl_uninstall(PyObject*, PyObject* args)
{
    char* text = NULL;
    if (!PyArg_ParseTuple(args, "s", &text)) return NULL;
    TUint uid = 0;
    if (ParseHex(text, uid) != KErrNone || uid == 0)
        return Py_BuildValue("i", (int)KErrArgument);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoUninstall(uid));
    if (trapped != KErrNone) res = trapped;
    delete tc;
    return Py_BuildValue("i", (int)res);
}

static PyObject* sl_apps(PyObject*, PyObject*)
{
    RApaLsSession ls;
    TInt e = ls.Connect();
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    PyObject* out = PyList_New(0);
    if (!out) { ls.Close(); return NULL; }
    e = ls.GetAllApps();
    // The list is built lazily after boot: EAppListInvalid means "not yet".
    TInt tries = 0;
    TApaAppInfo* info = new TApaAppInfo;
    if (!info) { ls.Close(); Py_DECREF(out); return PyErr_NoMemory(); }
    while (e == KErrNone) {
        TInt r = ls.GetNextApp(*info);
        if (r == RApaLsSession::EAppListInvalid && tries < 20) {
            tries++;
            User::After(250000);
            ls.GetAllApps();
            continue;
        }
        if (r != KErrNone) break;
        PyObject* uid = HexText((TUint)info->iUid.iUid);
        PyObject* cap = ToUnicode(info->iCaption);
        PyObject* exe = ToUnicode(info->iFullName);
        if (uid && cap && exe) {
            PyObject* t = Py_BuildValue("(OOO)", uid, cap, exe);
            if (t) { PyList_Append(out, t); Py_DECREF(t); }
        }
        Py_XDECREF(uid); Py_XDECREF(cap); Py_XDECREF(exe);
    }
    delete info;
    ls.Close();
    return out;
}

static TInt DoStartApp(TUint aUid)
{
    RApaLsSession ls;
    TInt e = ls.Connect();
    if (e != KErrNone) return e;
    TApaAppInfo* info = new TApaAppInfo;
    if (!info) { ls.Close(); return KErrNoMemory; }
    e = ls.GetAppInfo(*info, TUid::Uid(aUid));
    if (e == KErrNone) {
        CApaCommandLine* cmd = NULL;
        TRAP(e, {
            cmd = CApaCommandLine::NewLC();
            cmd->SetExecutableNameL(info->iFullName);
            cmd->SetCommandL(EApaCommandRun);
            User::LeaveIfError(ls.StartApp(*cmd));
            CleanupStack::PopAndDestroy(cmd);
        });
        if (e != KErrNone) {
            // Fallback: start the exe directly (no document, no command line).
            RProcess p;
            TInt e2 = p.Create(info->iFullName, KNullDesC);
            if (e2 == KErrNone) { p.Resume(); p.Close(); e = KErrNone; }
        }
    }
    delete info;
    ls.Close();
    return e;
}

static PyObject* sl_start_app(PyObject*, PyObject* args)
{
    char* text = NULL;
    if (!PyArg_ParseTuple(args, "s", &text)) return NULL;
    TUint uid = 0;
    if (ParseHex(text, uid) != KErrNone || uid == 0)
        return Py_BuildValue("i", (int)KErrArgument);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoStartApp(uid));
    delete tc;
    if (trapped != KErrNone) res = trapped;
    return Py_BuildValue("i", (int)res);
}

static PyObject* sl_procs(PyObject*, PyObject*)
{
    PyObject* out = PyList_New(0);
    if (!out) return NULL;
    TProcessId self = RProcess().Id();
    TFindProcess find(_L("*"));
    TFullName name;
    while (find.Next(name) == KErrNone) {
        RProcess p;
        TUint sid = 0;
        TInt prio = 0, exitType = -1, isSelf = 0;
        if (p.Open(find) == KErrNone) {
            sid = (TUint)p.SecureId().iId;
            prio = (TInt)p.Priority();
            exitType = (TInt)p.ExitType();
            isSelf = (p.Id() == self) ? 1 : 0;
            p.Close();
        }
        PyObject* n = ToUnicode(name);
        PyObject* s = HexText(sid);
        if (n && s) {
            PyObject* t = Py_BuildValue("(OOiii)", n, s, (int)prio, (int)exitType, (int)isSelf);
            if (t) { PyList_Append(out, t); Py_DECREF(t); }
        }
        Py_XDECREF(n); Py_XDECREF(s);
    }
    return out;
}

static PyObject* sl_kill_proc(PyObject*, PyObject* args)
{
    Py_UNICODE* name = NULL;
    int len = 0;
    if (!PyArg_ParseTuple(args, "u#", &name, &len)) return NULL;
    if (len <= 0 || len > KMaxFullName) return Py_BuildValue("i", (int)KErrArgument);
    TPtrC n((const TUint16*)name, len);
    RProcess p;
    TInt e = p.Open(n);
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    if (p.Id() == RProcess().Id()) { p.Close(); return Py_BuildValue("i", (int)KErrAccessDenied); }
    if (p.ExitType() != EExitPending) { p.Close(); return Py_BuildValue("i", (int)KErrDied); }
    p.Kill(KErrNone);
    p.Close();
    return Py_BuildValue("i", 0);
}

static PyObject* sl_uptime_s(PyObject*, PyObject*)
{
    TInt period = 0;
    if (HAL::Get(HAL::ENanoTickPeriod, period) != KErrNone || period <= 0)
        period = 1000;
    TInt64 us = (TInt64)User::NTickCount() * (TInt64)period;
    return Py_BuildValue("i", (int)(us / 1000000));
}

static const PyMethodDef sl_methods[] = {
    {"install",       (PyCFunction)sl_install,       METH_VARARGS, NULL},
    {"uninstall",     (PyCFunction)sl_uninstall,     METH_VARARGS, NULL},
    {"apps",          (PyCFunction)sl_apps,          METH_VARARGS, NULL},
    {"start_app",     (PyCFunction)sl_start_app,     METH_VARARGS, NULL},
    {"procs",         (PyCFunction)sl_procs,         METH_VARARGS, NULL},
    {"kill_proc",     (PyCFunction)sl_kill_proc,     METH_VARARGS, NULL},
    {"uptime_s",      (PyCFunction)sl_uptime_s,      METH_VARARGS, NULL},
    {"is_foreground", (PyCFunction)sl_is_foreground, METH_VARARGS, NULL},
    {"crc32",         (PyCFunction)sl_crc32,         METH_VARARGS, NULL},
    {"screen_size",   (PyCFunction)sl_screen_size,   METH_VARARGS, NULL},
    {"capture",       (PyCFunction)sl_capture,       METH_VARARGS, NULL},
    {"capabilities",  (PyCFunction)sl_capabilities,  METH_VARARGS, NULL},
    {"device_facts",  (PyCFunction)sl_device_facts,  METH_VARARGS, NULL},
    {"inject_key",    (PyCFunction)sl_inject_key,    METH_VARARGS, NULL},
    {"send_char",     (PyCFunction)sl_send_char,     METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL}
};

extern "C" {
DL_EXPORT(void) init_symbiolink(void)
{
    Py_InitModule("_symbiolink", (PyMethodDef*)sl_methods);
}
}
