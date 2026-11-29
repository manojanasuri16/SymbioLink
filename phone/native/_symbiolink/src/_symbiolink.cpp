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

static const PyMethodDef sl_methods[] = {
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
