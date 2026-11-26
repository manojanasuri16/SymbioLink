/*
 * symbridge.pyd - the parts of SymbianBridge that Python cannot reach.
 *
 *   screen_size()        -> (width, height) from HAL, else the WS screen device
 *   capture(image)       -> 0 or a negative Symbian error code
 *                           Copies the whole screen into a PyS60
 *                           graphics.Image (the CFbsBitmap behind it).
 *   device_facts()       -> dict: display_w, display_h, machine_uid, ram_free,
 *                           screen_mode, capabilities (list of names)
 *   capabilities()       -> tuple of capability names this process actually holds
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

/* ----------------------------------------------------------- python API */

static PyObject* sb_screen_size(PyObject*, PyObject*)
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

static PyObject* sb_capture(PyObject*, PyObject* args)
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

static PyObject* sb_capabilities(PyObject*, PyObject*)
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

static PyObject* sb_device_facts(PyObject*, PyObject*)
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

    PyObject* caps = sb_capabilities(NULL, NULL);
    if (caps) {
        PyDict_SetItemString(facts, "capabilities", caps);
        Py_DECREF(caps);
    }
    return facts;
}

static const PyMethodDef sb_methods[] = {
    {"screen_size",   (PyCFunction)sb_screen_size,   METH_VARARGS, NULL},
    {"capture",       (PyCFunction)sb_capture,       METH_VARARGS, NULL},
    {"capabilities",  (PyCFunction)sb_capabilities,  METH_VARARGS, NULL},
    {"device_facts",  (PyCFunction)sb_device_facts,  METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL}
};

extern "C" {
DL_EXPORT(void) initsymbridge(void)
{
    Py_InitModule("symbridge", (PyMethodDef*)sb_methods);
}
}
