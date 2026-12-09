/*
 * _symbiolink.pyd - the parts of SymbioLink that Python cannot reach.
 *
 *   screen_size()        -> (width, height) from HAL, else the WS screen device
 *   capture(image)       -> 0 or a negative Symbian error code
 *                           Copies the whole screen into a PyS60
 *                           graphics.Image (the CFbsBitmap behind it).
 *   capture_delta(full=0, level=1) -> list of rgb565z payloads ([] = no
 *                           change) or a negative Symbian error; see the
 *                           "delta stream" section. delta_free() drops its
 *                           buffers.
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
 *   inject_pointer(x, y, action) -> 0 or error (0.7.0): a touch event at
 *                           screen (frame) coordinates, action 0 down, 1 move,
 *                           2 up; mapped back through the screen rotation.
 *   screen_geometry()    -> (w, h, rotation 0-3, touch 0/1) or error.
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
 *   kill_self()          -> never returns: RProcess().Kill(KErrNone) on the
 *                           app's own process (last step of a self-update
 *                           handover; kill_proc refuses the own process).
 *   claim_instance(name) -> 0 when this process now owns the global mutex
 *                           <name> (held until the process dies), or
 *                           KErrAlreadyExists when another process holds it:
 *                           the app's single-instance guard (0.6.1).
 *   uptime_s()           -> seconds since boot (User::NTickCount x
 *                           HAL ENanoTickPeriod), for the boot-start check.
 *   clip_get() / clip_set(text) -> the system clipboard's plain text
 *                           (CClipboard + CPlainText over RFs, 0.6.x).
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
#include <f32file.h>
#include <baclipb.h>
#include <txtetext.h>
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

/* Touch (0.7.0). Current screen size (in the current rotation) and the
 * rotation of the current screen mode, as the window server sees them
 * (CScreen::Orientation() = the mode's iRotation, which is what
 * GetScreenModeSizeAndRotation reports). */
static TInt ScreenGeometry(TSize& aSize, TInt& aRot)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return e;
    aSize = gScreen->SizeInPixels();
    TPixelsAndRotation pr;
    gScreen->GetScreenModeSizeAndRotation(gScreen->CurrentScreenMode(), pr);
    aRot = (TInt)pr.iRotation;       // CFbsBitGc::TGraphicsOrientation 0..3
    return KErrNone;
}

/* Pointer injection. On hardware the window server rotates every raw pointer
 * event (also SimulateRawEvent ones) from digitiser space into the current
 * rotation: TWsPointer::PreProcessDriverEvent -> TranslateCoordsOnRotation in
 * the NGA wserv (Symbian^3/Belle, windowing/windowserver/nga/SERVER/
 * POINTER.CPP). Its forward map, with S = SizeInPixels()-(1,1):
 *   90:  L = (p.y, S.h - p.x)   180: L = S - p   270: L = (S.w - p.y, p.x)
 * so a point in screen (= captured frame) coordinates is mapped back here.
 * aAction: 0 down, 1 move, 2 up. The event is zero-filled first: Symbian^3
 * reuses the old spare byte as the pointer number, and TRawEvent::Set leaves
 * it alone (a stale value makes wserv drop the event on multi-touch phones). */
static TInt DoInjectPointer(TInt aX, TInt aY, TInt aAction)
{
    TSize size;
    TInt rot = 0;
    TInt e = ScreenGeometry(size, rot);
    if (e != KErrNone) return e;
    if (aX < 0 || aY < 0 || aX >= size.iWidth || aY >= size.iHeight)
        return KErrArgument;
    TInt sw = size.iWidth - 1, sh = size.iHeight - 1;
    TInt px = aX, py = aY;
    switch (rot) {
    case 1: px = sh - aY; py = aX; break;            // EGraphicsOrientationRotated90
    case 2: px = sw - aX; py = sh - aY; break;       // Rotated180
    case 3: px = aY; py = sw - aX; break;            // Rotated270
    default: break;
    }
    TRawEvent::TType type = TRawEvent::EButton1Down;
    if (aAction == 1) type = TRawEvent::EPointerMove;
    else if (aAction == 2) type = TRawEvent::EButton1Up;
    TRawEvent ev;
    Mem::FillZ(&ev, sizeof(ev));
    ev.Set(type, px, py);
    gWs.SimulateRawEvent(ev);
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

/* ------------------------------------------------- delta stream (rgb565z)
 *
 * capture_delta(full=0, level=1) -> list of payload strings, or a negative
 * Symbian error (int). [] means "nothing changed since the last call".
 *
 * The screen is copied into an EColor64K bitmap owned here, the pixels are
 * copied out under LockHeap (so the font/bitmap server heap is held for a
 * memcpy only), then compared with the previous frame in 16-row bands. Each
 * run of changed bands becomes one rectangle: the union of the changed column
 * spans, raw RGB565 little-endian, zlib-compressed (ezlib, one z_stream kept
 * across calls). Rectangles are packed into payloads of at most 65536 bytes
 * (one SL/1 DATA frame each). Layout (little-endian), see docs/PROTOCOL.md:
 *
 *   payload: u8 'Z', u8 flags (1 keyframe, 2 last piece of the frame),
 *            u16 frame number, u16 screen w, u16 screen h, u16 rect count,
 *            u16 piece index, then rect count x
 *   rect:    u16 x, u16 y, u16 w, u16 h, u32 zlen, zlen bytes zlib data
 *
 * A keyframe (full=1, the first call, or a screen size change) sends every
 * band at full width. delta_free() releases the buffers (stream stopped).
 */

#include <zlib.h>

const TInt KBandRows = 16;
const TInt KMaxRectRaw = 32768;           // raw bytes per rect (<= 64 rows x 240)
const TInt KMaxPayload = 65536;           // SL/1 MAX_PAYLOAD
const TInt KPieceHead = 12;
const TInt KRectHead = 12;

static CFbsBitmap* gDBmp = NULL;
static TUint8* gDCur = NULL;              // this frame, packed rows (w*2)
static TUint8* gDPrev = NULL;             // previous frame
static TUint8* gDRect = NULL;             // one rect, contiguous rows
static TUint8* gDZ = NULL;                // deflate output for one rect
static TUint8* gDPay = NULL;              // payload being packed
static TInt gDZCap = 0;
static TInt gDW = 0, gDH = 0;
static TBool gDHavePrev = EFalse;
static TUint gDFrame = 0;
static z_stream gDStream;
static TInt gDLevel = -1;                 // -1: z_stream not initialised

static void DeltaFree()
{
    delete gDBmp; gDBmp = NULL;
    User::Free(gDCur); gDCur = NULL;
    User::Free(gDPrev); gDPrev = NULL;
    User::Free(gDRect); gDRect = NULL;
    User::Free(gDZ); gDZ = NULL;
    User::Free(gDPay); gDPay = NULL;
    if (gDLevel >= 0) { deflateEnd(&gDStream); gDLevel = -1; }
    gDW = gDH = 0;
    gDHavePrev = EFalse;
}

static TInt DeltaSetup(TSize aSize, TInt aLevel)
{
    if (!gDBmp || aSize.iWidth != gDW || aSize.iHeight != gDH) {
        DeltaFree();
        if (aSize.iWidth <= 0 || aSize.iHeight <= 0 || aSize.iWidth > 2048
                || aSize.iHeight > 2048)
            return KErrArgument;
        gDBmp = new CFbsBitmap;
        if (!gDBmp) return KErrNoMemory;
        TInt e = gDBmp->Create(aSize, EColor64K);
        if (e != KErrNone) { DeltaFree(); return e; }
        TInt frame = aSize.iWidth * aSize.iHeight * 2;
        TInt rawMax = aSize.iWidth * 2 * KBandRows;   // one band always fits
        if (rawMax < KMaxRectRaw) rawMax = KMaxRectRaw;
        gDZCap = rawMax + rawMax / 8 + 256;            // zlib 1.1.3: no deflateBound
        gDCur = (TUint8*)User::Alloc(frame);
        gDPrev = (TUint8*)User::Alloc(frame);
        gDRect = (TUint8*)User::Alloc(rawMax);
        gDZ = (TUint8*)User::Alloc(gDZCap);
        gDPay = (TUint8*)User::Alloc(KMaxPayload);
        if (!gDCur || !gDPrev || !gDRect || !gDZ || !gDPay) { DeltaFree(); return KErrNoMemory; }
        gDW = aSize.iWidth;
        gDH = aSize.iHeight;
        gDHavePrev = EFalse;
    }
    if (gDLevel != aLevel) {
        if (gDLevel >= 0) { deflateEnd(&gDStream); gDLevel = -1; }
        Mem::FillZ(&gDStream, sizeof(gDStream));
        if (deflateInit2(&gDStream, aLevel, Z_DEFLATED, 15, 8, Z_DEFAULT_STRATEGY) != Z_OK)
            return KErrNoMemory;
        gDLevel = aLevel;
    }
    return KErrNone;
}

static inline void Put16(TUint8* p, TUint v) { p[0] = (TUint8)(v & 0xFF); p[1] = (TUint8)((v >> 8) & 0xFF); }
static inline void Put32(TUint8* p, TUint v) { Put16(p, v & 0xFFFF); Put16(p + 2, (v >> 16) & 0xFFFF); }

/* Column span [aX0, aX1] that differs in rows [aY, aY+aRows); EFalse if none. */
static TBool BandSpan(TInt aY, TInt aRows, TInt& aX0, TInt& aX1)
{
    TInt rowBytes = gDW * 2;
    TInt x0 = gDW, x1 = -1;
    for (TInt y = aY; y < aY + aRows; y++) {
        const TUint8* c8 = gDCur + y * rowBytes;
        const TUint8* p8 = gDPrev + y * rowBytes;
        if (Mem::Compare(c8, rowBytes, p8, rowBytes) == 0) continue;
        const TUint16* c = (const TUint16*)c8;
        const TUint16* p = (const TUint16*)p8;
        TInt l = 0;
        while (l < x0 && c[l] == p[l]) l++;
        if (l < x0) x0 = l;
        TInt r = gDW - 1;
        while (r > x1 && c[r] == p[r]) r--;
        if (r > x1) x1 = r;
    }
    if (x1 < 0) return EFalse;
    aX0 = x0;
    aX1 = x1;
    return ETrue;
}

class TDeltaPacker
{
public:
    TDeltaPacker(PyObject* aList, TUint aFrame, TBool aKey)
        : iList(aList), iFrame(aFrame), iKey(aKey), iLen(0), iRects(0), iPiece(0) {}

    void Begin()
    {
        iLen = KPieceHead;
        iRects = 0;
    }

    /* Finish the current payload as a Python string. -1 on a Python error. */
    TInt Flush(TBool aLast)
    {
        TUint8* p = gDPay;
        p[0] = 'Z';
        p[1] = (TUint8)((iKey ? 1 : 0) | (aLast ? 2 : 0));
        Put16(p + 2, iFrame & 0xFFFF);
        Put16(p + 4, gDW);
        Put16(p + 6, gDH);
        Put16(p + 8, iRects);
        Put16(p + 10, iPiece);
        PyObject* s = PyString_FromStringAndSize((const char*)gDPay, iLen);
        if (!s) return -1;
        TInt e = PyList_Append(iList, s);
        Py_DECREF(s);
        if (e != 0) return -1;
        iPiece++;
        Begin();
        return 0;
    }

    /* Compress one rect and add it; flushes first when it would not fit.
       Returns 0, -1 (Python error) or a Symbian error. */
    TInt Add(TInt aX, TInt aY, TInt aW, TInt aH)
    {
        TInt rowBytes = aW * 2;
        TInt raw = rowBytes * aH;
        for (TInt y = 0; y < aH; y++)
            Mem::Copy(gDRect + y * rowBytes, gDCur + (aY + y) * gDW * 2 + aX * 2, rowBytes);
        if (deflateReset(&gDStream) != Z_OK) return KErrGeneral;
        gDStream.next_in = (Bytef*)gDRect;
        gDStream.avail_in = (uInt)raw;
        gDStream.next_out = (Bytef*)gDZ;
        gDStream.avail_out = (uInt)gDZCap;
        int zr = deflate(&gDStream, Z_FINISH);
        if (zr != Z_STREAM_END) return KErrOverflow;
        TInt zlen = gDZCap - (TInt)gDStream.avail_out;
        if (KPieceHead + KRectHead + zlen > KMaxPayload) return KErrOverflow;
        if (iLen + KRectHead + zlen > KMaxPayload) {
            if (Flush(EFalse) != 0) return -1;
        }
        TUint8* p = gDPay + iLen;
        Put16(p, aX); Put16(p + 2, aY); Put16(p + 4, aW); Put16(p + 6, aH);
        Put32(p + 8, (TUint)zlen);
        Mem::Copy(p + KRectHead, gDZ, zlen);
        iLen += KRectHead + zlen;
        iRects++;
        return 0;
    }

private:
    PyObject* iList;
    TUint iFrame;
    TBool iKey;
    TInt iLen;
    TInt iRects;
    TInt iPiece;
};

/* Copies the screen into gDCur. */
static TInt DeltaGrab(TInt aLevel)
{
    TInt e = OpenScreen();
    if (e != KErrNone) return e;
    TSize size = gScreen->SizeInPixels();
    e = DeltaSetup(size, aLevel);
    if (e != KErrNone) return e;
    e = gScreen->CopyScreenToBitmap(gDBmp);
    if (e != KErrNone) return e;
    TInt stride = CFbsBitmap::ScanLineLength(gDW, EColor64K);
    TInt rowBytes = gDW * 2;
    gDBmp->LockHeap();
    const TUint8* src = (const TUint8*)gDBmp->DataAddress();
    if (stride == rowBytes) {
        Mem::Copy(gDCur, src, rowBytes * gDH);
    } else {
        for (TInt y = 0; y < gDH; y++)
            Mem::Copy(gDCur + y * rowBytes, src + y * stride, rowBytes);
    }
    gDBmp->UnlockHeap();
    return KErrNone;
}

static PyObject* sl_capture_delta(PyObject*, PyObject* args)
{
    int full = 0, level = 1;
    if (!PyArg_ParseTuple(args, "|ii", &full, &level)) return NULL;
    if (level < 1 || level > 9) level = 1;

    TInt e = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, e = DeltaGrab(level));
    delete tc;
    if (trapped != KErrNone) e = trapped;
    if (e != KErrNone) return Py_BuildValue("i", (int)e);

    TBool key = full || !gDHavePrev;
    PyObject* out = PyList_New(0);
    if (!out) return NULL;
    TDeltaPacker pack(out, gDFrame + 1, key);
    pack.Begin();
    TInt runY = -1, runRows = 0, runX0 = 0, runX1 = 0, rects = 0;
    TInt res = 0;
    for (TInt y = 0; y < gDH && res == 0; y += KBandRows) {
        TInt rows = gDH - y;
        if (rows > KBandRows) rows = KBandRows;
        TInt x0 = 0, x1 = gDW - 1;
        TBool changed = key ? ETrue : BandSpan(y, rows, x0, x1);
        if (changed && runY >= 0) {
            TInt ux0 = x0 < runX0 ? x0 : runX0;
            TInt ux1 = x1 > runX1 ? x1 : runX1;
            if ((ux1 - ux0 + 1) * 2 * (runRows + rows) <= KMaxRectRaw) {
                runX0 = ux0; runX1 = ux1; runRows += rows;
                continue;
            }
        }
        if (runY >= 0) {
            res = pack.Add(runX0, runY, runX1 - runX0 + 1, runRows);
            rects++;
            runY = -1;
        }
        if (changed) {
            runY = y; runRows = rows; runX0 = x0; runX1 = x1;
        }
    }
    if (res == 0 && runY >= 0) {
        res = pack.Add(runX0, runY, runX1 - runX0 + 1, runRows);
        rects++;
    }
    if (res == 0 && rects > 0) res = pack.Flush(ETrue);
    if (res != 0) {
        Py_DECREF(out);
        if (res == -1) return NULL;
        gDHavePrev = EFalse;          // next call is a keyframe again
        return Py_BuildValue("i", (int)res);
    }
    if (rects > 0) {
        gDFrame++;
        TUint8* t = gDPrev; gDPrev = gDCur; gDCur = t;
        gDHavePrev = ETrue;
    }
    return out;
}

static PyObject* sl_delta_free(PyObject*, PyObject*)
{
    DeltaFree();
    Py_INCREF(Py_None);
    return Py_None;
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


static PyObject* sl_inject_pointer(PyObject*, PyObject* args)
{
    int x = 0, y = 0, action = 0;
    if (!PyArg_ParseTuple(args, "iii", &x, &y, &action)) return NULL;
    if (action < 0 || action > 2) return Py_BuildValue("i", (int)KErrArgument);
    TInt res = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, res = DoInjectPointer(x, y, action));
    delete tc;
    if (trapped != KErrNone) res = trapped;
    return Py_BuildValue("i", (int)res);
}

static TInt HasPen()
{
    TInt pen = 0;
    if (HAL::Get(HALData::EPen, pen) != KErrNone) pen = 0;
    return pen ? 1 : 0;
}

/* screen_geometry() -> (w, h, rotation 0-3, touch 0/1) or a negative error:
 * the size in the current rotation, the rotation the window server applies
 * to pointer events, and HAL EPen (a digitiser is present). */
static PyObject* sl_screen_geometry(PyObject*, PyObject*)
{
    TSize size;
    TInt rot = 0;
    TInt e = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, e = ScreenGeometry(size, rot));
    delete tc;
    if (trapped != KErrNone) e = trapped;
    if (e != KErrNone) return Py_BuildValue("i", (int)e);
    return Py_BuildValue("(iiii)", (int)size.iWidth, (int)size.iHeight,
                         (int)rot, (int)HasPen());
}

/* The current screen size: the WS screen device first (it follows rotation,
 * and it is what CopyScreenToBitmap copies), HAL's panel size as fallback. */
static PyObject* sl_screen_size(PyObject*, PyObject*)
{
    TInt w = 0, h = 0;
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
    if (w <= 0 || h <= 0) {
        w = h = 0;
        if (HAL::Get(HALData::EDisplayXPixels, w) != KErrNone || w <= 0) w = 0;
        if (HAL::Get(HALData::EDisplayYPixels, h) != KErrNone || h <= 0) h = 0;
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

    TInt rot = 0;
    TInt err;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAP(err, {
        TSize size;
        if (ScreenGeometry(size, rot) == KErrNone) {
            // current rotation (landscape on a turned touch phone), not the
            // HAL panel size
            if (size.iWidth > 0 && size.iHeight > 0) {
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
    v = PyInt_FromLong(rot);          PyDict_SetItemString(facts, "rotation", v);  Py_DECREF(v);
    v = PyInt_FromLong(HasPen());     PyDict_SetItemString(facts, "touch", v);     Py_DECREF(v);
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

static PyObject* sl_kill_self(PyObject*, PyObject*)
{
    RProcess().Kill(KErrNone);
    return Py_BuildValue("i", 0);     // not reached
}

// The handle is deliberately never closed (no static: a pyd has no writable
// static data): the kernel drops it, and the global name with it, when this
// process exits or is killed. Call it once per process.
static PyObject* sl_claim_instance(PyObject*, PyObject* args)
{
    Py_UNICODE* name = NULL;
    int len = 0;
    if (!PyArg_ParseTuple(args, "u#", &name, &len)) return NULL;
    if (len <= 0 || len > KMaxKernelName) return Py_BuildValue("i", (int)KErrArgument);
    TPtrC n((const TUint16*)name, len);
    RMutex m;
    TInt e = m.CreateGlobal(n);
    return Py_BuildValue("i", (int)e);
}

static PyObject* sl_uptime_s(PyObject*, PyObject*)
{
    TInt period = 0;
    if (HAL::Get(HAL::ENanoTickPeriod, period) != KErrNone || period <= 0)
        period = 1000;
    TInt64 us = (TInt64)User::NTickCount() * (TInt64)period;
    return Py_BuildValue("i", (int)(us / 1000000));
}

/* ------------------------------------------------------------- clipboard
 *
 * clip_get()     -> unicode text, or a negative Symbian error (int)
 * clip_set(text) -> 0 or a negative Symbian error
 *
 * The system clipboard is a file store (CClipboard, bafl) read and written
 * through RFs; plain text goes in as a CPlainText stream
 * (KClipboardUidTypePlainText), the same as every S60 editor's Copy/Paste.
 * An empty clipboard (no file, or no plain text in it) reads as u"".
 * Paragraph delimiters (U+2029) / line breaks (U+2028) become "\n" on the
 * way out and "\n" becomes U+2029 on the way in. No capability is needed.
 */
const TInt KClipMax = 65536;

static TInt DoClipGet(HBufC*& aOut)
{
    aOut = NULL;
    RFs fs;
    TInt e = fs.Connect();
    if (e != KErrNone) return e;
    TRAP(e, {
        CClipboard* cb = CClipboard::NewForReadingLC(fs);
        CPlainText* text = CPlainText::NewL();
        CleanupStack::PushL(text);
        text->PasteFromStoreL(cb->Store(), cb->StreamDictionary(), 0);
        TInt len = text->DocumentLength();
        if (len > KClipMax) len = KClipMax;
        aOut = HBufC::NewL(len > 0 ? len : 1);
        TPtr p = aOut->Des();
        if (len > 0) text->Extract(p, 0, len);
        CleanupStack::PopAndDestroy(2, cb);
    });
    fs.Close();
    if (e == KErrNotFound || e == KErrPathNotFound || e == KErrEof) {
        delete aOut;
        aOut = HBufC::New(1);
        return aOut ? KErrNone : KErrNoMemory;
    }
    if (e != KErrNone) { delete aOut; aOut = NULL; }
    return e;
}

static TInt DoClipSet(const TDesC& aText)
{
    RFs fs;
    TInt e = fs.Connect();
    if (e != KErrNone) return e;
    TRAP(e, {
        HBufC* buf = aText.AllocLC();
        TPtr p = buf->Des();
        for (TInt i = 0; i < p.Length(); i++)
            if (p[i] == '\n') p[i] = CEditableText::EParagraphDelimiter;
        CClipboard* cb = CClipboard::NewForWritingLC(fs);
        CPlainText* text = CPlainText::NewL();
        CleanupStack::PushL(text);
        text->InsertL(0, *buf);
        text->CopyToStoreL(cb->Store(), cb->StreamDictionary(), 0, text->DocumentLength());
        cb->CommitL();
        CleanupStack::PopAndDestroy(3, buf);
    });
    fs.Close();
    return e;
}

static PyObject* sl_clip_get(PyObject*, PyObject*)
{
    HBufC* out = NULL;
    TInt e = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, e = DoClipGet(out));
    delete tc;
    if (trapped != KErrNone) { delete out; out = NULL; e = trapped; }
    if (e != KErrNone || !out) { delete out; return Py_BuildValue("i", (int)e); }
    TPtr p = out->Des();
    for (TInt i = 0; i < p.Length(); i++) {
        TUint c = p[i];
        if (c == 0x2029 || c == 0x2028) p[i] = '\n';
    }
    PyObject* res = ToUnicode(*out);
    delete out;
    return res;
}

static PyObject* sl_clip_set(PyObject*, PyObject* args)
{
    Py_UNICODE* text = NULL;
    int len = 0;
    if (!PyArg_ParseTuple(args, "u#", &text, &len)) return NULL;
    if (len < 0 || len > KClipMax) return Py_BuildValue("i", (int)KErrTooBig);
    TPtrC t((const TUint16*)text, len);
    TInt e = KErrGeneral;
    CTrapCleanup* tc = CTrapCleanup::New();
    TRAPD(trapped, e = DoClipSet(t));
    delete tc;
    if (trapped != KErrNone) e = trapped;
    return Py_BuildValue("i", (int)e);
}

static const PyMethodDef sl_methods[] = {
    {"clip_get",      (PyCFunction)sl_clip_get,      METH_VARARGS, NULL},
    {"clip_set",      (PyCFunction)sl_clip_set,      METH_VARARGS, NULL},
    {"install",       (PyCFunction)sl_install,       METH_VARARGS, NULL},
    {"uninstall",     (PyCFunction)sl_uninstall,     METH_VARARGS, NULL},
    {"apps",          (PyCFunction)sl_apps,          METH_VARARGS, NULL},
    {"start_app",     (PyCFunction)sl_start_app,     METH_VARARGS, NULL},
    {"procs",         (PyCFunction)sl_procs,         METH_VARARGS, NULL},
    {"kill_proc",     (PyCFunction)sl_kill_proc,     METH_VARARGS, NULL},
    {"kill_self",     (PyCFunction)sl_kill_self,     METH_VARARGS, NULL},
    {"claim_instance",(PyCFunction)sl_claim_instance,METH_VARARGS, NULL},
    {"uptime_s",      (PyCFunction)sl_uptime_s,      METH_VARARGS, NULL},
    {"is_foreground", (PyCFunction)sl_is_foreground, METH_VARARGS, NULL},
    {"crc32",         (PyCFunction)sl_crc32,         METH_VARARGS, NULL},
    {"screen_size",   (PyCFunction)sl_screen_size,   METH_VARARGS, NULL},
    {"capture",       (PyCFunction)sl_capture,       METH_VARARGS, NULL},
    {"capture_delta", (PyCFunction)sl_capture_delta, METH_VARARGS, NULL},
    {"delta_free",    (PyCFunction)sl_delta_free,    METH_VARARGS, NULL},
    {"capabilities",  (PyCFunction)sl_capabilities,  METH_VARARGS, NULL},
    {"device_facts",  (PyCFunction)sl_device_facts,  METH_VARARGS, NULL},
    {"inject_key",    (PyCFunction)sl_inject_key,    METH_VARARGS, NULL},
    {"send_char",     (PyCFunction)sl_send_char,     METH_VARARGS, NULL},
    {"inject_pointer",(PyCFunction)sl_inject_pointer,METH_VARARGS, NULL},
    {"screen_geometry",(PyCFunction)sl_screen_geometry,METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL}
};

extern "C" {
DL_EXPORT(void) init_symbiolink(void)
{
    Py_InitModule("_symbiolink", (PyMethodDef*)sl_methods);
}
}
