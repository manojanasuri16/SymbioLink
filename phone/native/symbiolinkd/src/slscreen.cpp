// slscreen.cpp - see slscreen.h. The rgb565z code is the delta stream of
// phone/native/_symbiolink/src/_symbiolink.cpp (capture_delta) with the
// payloads appended to an RPointerArray instead of a Python list; the bytes
// on the wire are identical (docs/PROTOCOL.md, "Stream formats").

#include "slscreen.h"
#include <e32event.h>
#include <imageconversion.h>
#include <icl/imagedata.h>
#include <icl/imagecodecdata.h>

_LIT8(KJpegMime, "image/jpeg");

// ================================================================ screen
CSlScreen* CSlScreen::NewL()
{
    CSlScreen* self = new (ELeave) CSlScreen;
    CleanupStack::PushL(self);
    self->ConstructL();
    CleanupStack::Pop(self);
    return self;
}

void CSlScreen::ConstructL()
{
    iDLevel = -1;
    User::LeaveIfError(iWs.Connect());
    iScreen = new (ELeave) CWsScreenDevice(iWs);
    User::LeaveIfError(iScreen->Construct());
}

CSlScreen::~CSlScreen()
{
    DeltaFree();
    delete iBmp;
    delete iScreen;
    iWs.Close();
}

TSize CSlScreen::Size() const
{
    return iScreen->SizeInPixels();
}

TInt CSlScreen::Grab(CFbsBitmap*& aBitmap)
{
    TSize size = iScreen->SizeInPixels();
    if (!iBmp || iBmp->SizeInPixels() != size) {
        delete iBmp;
        iBmp = new CFbsBitmap;
        if (!iBmp) return KErrNoMemory;
        TInt e = iBmp->Create(size, EColor64K);
        if (e != KErrNone) { delete iBmp; iBmp = NULL; return e; }
    }
    TInt e = iScreen->CopyScreenToBitmap(iBmp);
    iWs.Flush();
    aBitmap = iBmp;
    return e;
}

TInt CSlScreen::InjectKey(TInt aScan, TInt aAction)
{
    User::ResetInactivityTime();
    TRawEvent ev;
    if (aAction == 0 || aAction == 1) {
        ev.Set(TRawEvent::EKeyDown, aScan);
        iWs.SimulateRawEvent(ev);
    }
    if (aAction == 0 || aAction == 2) {
        ev.Set(TRawEvent::EKeyUp, aScan);
        iWs.SimulateRawEvent(ev);
    }
    iWs.Flush();
    return KErrNone;
}

TInt CSlScreen::Rotation() const
{
    TPixelsAndRotation pr;
    iScreen->GetScreenModeSizeAndRotation(iScreen->CurrentScreenMode(), pr);
    return (TInt)pr.iRotation;
}

// Same mapping as DoInjectPointer in _symbiolink.cpp (see the comment there:
// wserv rotates raw pointer events from digitiser space, so map back).
TInt CSlScreen::InjectPointer(TInt aX, TInt aY, TInt aAction)
{
    TSize size = iScreen->SizeInPixels();
    if (aX < 0 || aY < 0 || aX >= size.iWidth || aY >= size.iHeight || aAction < 0 || aAction > 2)
        return KErrArgument;
    User::ResetInactivityTime();
    TInt sw = size.iWidth - 1, sh = size.iHeight - 1;
    TInt px = aX, py = aY;
    switch (Rotation()) {
    case 1: px = sh - aY; py = aX; break;
    case 2: px = sw - aX; py = sh - aY; break;
    case 3: px = aY; py = sw - aX; break;
    default: break;
    }
    TRawEvent::TType type = aAction == 0 ? TRawEvent::EButton1Down
                          : aAction == 1 ? TRawEvent::EPointerMove : TRawEvent::EButton1Up;
    TRawEvent ev;
    Mem::FillZ(&ev, sizeof(ev));     // pointer number byte on Symbian^3
    ev.Set(type, px, py);
    iWs.SimulateRawEvent(ev);
    iWs.Flush();
    return KErrNone;
}

TInt CSlScreen::SendChar(TUint aCode)
{
    User::ResetInactivityTime();
    TKeyEvent key;
    key.iCode = aCode;
    key.iScanCode = 0;
    key.iModifiers = 0;
    key.iRepeats = 0;
    iWs.SimulateKeyEvent(key);
    iWs.Flush();
    return KErrNone;
}

// ============================================================ rgb565z
const TInt KBandRows = 16;
const TInt KMaxRectRaw = 32768;
const TInt KMaxPayload = 65536;
const TInt KPieceHead = 12;
const TInt KRectHead = 12;

static inline void Put16(TUint8* p, TUint v) { p[0] = (TUint8)(v & 0xFF); p[1] = (TUint8)((v >> 8) & 0xFF); }
static inline void Put32(TUint8* p, TUint v) { Put16(p, v & 0xFFFF); Put16(p + 2, (v >> 16) & 0xFFFF); }

void CSlScreen::DeltaFree()
{
    delete iDBmp; iDBmp = NULL;
    User::Free(iDCur); iDCur = NULL;
    User::Free(iDPrev); iDPrev = NULL;
    User::Free(iDRect); iDRect = NULL;
    User::Free(iDZ); iDZ = NULL;
    User::Free(iDPay); iDPay = NULL;
    if (iDLevel >= 0) { deflateEnd(&iDStream); iDLevel = -1; }
    iDW = iDH = 0;
    iDHavePrev = EFalse;
}

TInt CSlScreen::DeltaSetup(TSize aSize, TInt aLevel)
{
    if (!iDBmp || aSize.iWidth != iDW || aSize.iHeight != iDH) {
        DeltaFree();
        if (aSize.iWidth <= 0 || aSize.iHeight <= 0 || aSize.iWidth > 2048
                || aSize.iHeight > 2048)
            return KErrArgument;
        iDBmp = new CFbsBitmap;
        if (!iDBmp) return KErrNoMemory;
        TInt e = iDBmp->Create(aSize, EColor64K);
        if (e != KErrNone) { DeltaFree(); return e; }
        TInt frame = aSize.iWidth * aSize.iHeight * 2;
        TInt rawMax = aSize.iWidth * 2 * KBandRows;
        if (rawMax < KMaxRectRaw) rawMax = KMaxRectRaw;
        iDZCap = rawMax + rawMax / 8 + 256;
        iDCur = (TUint8*)User::Alloc(frame);
        iDPrev = (TUint8*)User::Alloc(frame);
        iDRect = (TUint8*)User::Alloc(rawMax);
        iDZ = (TUint8*)User::Alloc(iDZCap);
        iDPay = (TUint8*)User::Alloc(KMaxPayload);
        if (!iDCur || !iDPrev || !iDRect || !iDZ || !iDPay) { DeltaFree(); return KErrNoMemory; }
        iDW = aSize.iWidth;
        iDH = aSize.iHeight;
        iDHavePrev = EFalse;
    }
    if (iDLevel != aLevel) {
        if (iDLevel >= 0) { deflateEnd(&iDStream); iDLevel = -1; }
        Mem::FillZ(&iDStream, sizeof(iDStream));
        if (deflateInit2(&iDStream, aLevel, Z_DEFLATED, 15, 8, Z_DEFAULT_STRATEGY) != Z_OK)
            return KErrNoMemory;
        iDLevel = aLevel;
    }
    return KErrNone;
}

TBool CSlScreen::BandSpan(TInt aY, TInt aRows, TInt& aX0, TInt& aX1)
{
    TInt rowBytes = iDW * 2;
    TInt x0 = iDW, x1 = -1;
    for (TInt y = aY; y < aY + aRows; y++) {
        const TUint8* c8 = iDCur + y * rowBytes;
        const TUint8* p8 = iDPrev + y * rowBytes;
        if (Mem::Compare(c8, rowBytes, p8, rowBytes) == 0) continue;
        const TUint16* c = (const TUint16*)c8;
        const TUint16* p = (const TUint16*)p8;
        TInt l = 0;
        while (l < x0 && c[l] == p[l]) l++;
        if (l < x0) x0 = l;
        TInt r = iDW - 1;
        while (r > x1 && c[r] == p[r]) r--;
        if (r > x1) x1 = r;
    }
    if (x1 < 0) return EFalse;
    aX0 = x0;
    aX1 = x1;
    return ETrue;
}

class TSlDeltaPacker
{
public:
    TSlDeltaPacker(CSlScreen& aS, RPointerArray<HBufC8>& aOut, TUint aFrame, TBool aKey)
        : iS(aS), iOut(aOut), iFrame(aFrame), iKey(aKey), iLen(KPieceHead), iRects(0), iPiece(0) {}

    TInt Flush(TBool aLast)
    {
        TUint8* p = iS.iDPay;
        p[0] = 'Z';
        p[1] = (TUint8)((iKey ? 1 : 0) | (aLast ? 2 : 0));
        Put16(p + 2, iFrame & 0xFFFF);
        Put16(p + 4, iS.iDW);
        Put16(p + 6, iS.iDH);
        Put16(p + 8, iRects);
        Put16(p + 10, iPiece);
        HBufC8* s = TPtrC8(iS.iDPay, iLen).Alloc();
        if (!s) return KErrNoMemory;
        TInt e = iOut.Append(s);
        if (e != KErrNone) { delete s; return e; }
        iPiece++;
        iLen = KPieceHead;
        iRects = 0;
        return KErrNone;
    }

    TInt Add(TInt aX, TInt aY, TInt aW, TInt aH)
    {
        TInt rowBytes = aW * 2;
        TInt raw = rowBytes * aH;
        for (TInt y = 0; y < aH; y++)
            Mem::Copy(iS.iDRect + y * rowBytes, iS.iDCur + (aY + y) * iS.iDW * 2 + aX * 2, rowBytes);
        z_stream& z = iS.iDStream;
        if (deflateReset(&z) != Z_OK) return KErrGeneral;
        z.next_in = (Bytef*)iS.iDRect;
        z.avail_in = (uInt)raw;
        z.next_out = (Bytef*)iS.iDZ;
        z.avail_out = (uInt)iS.iDZCap;
        if (deflate(&z, Z_FINISH) != Z_STREAM_END) return KErrOverflow;
        TInt zlen = iS.iDZCap - (TInt)z.avail_out;
        if (KPieceHead + KRectHead + zlen > KMaxPayload) return KErrOverflow;
        if (iLen + KRectHead + zlen > KMaxPayload) {
            TInt e = Flush(EFalse);
            if (e != KErrNone) return e;
        }
        TUint8* p = iS.iDPay + iLen;
        Put16(p, aX); Put16(p + 2, aY); Put16(p + 4, aW); Put16(p + 6, aH);
        Put32(p + 8, (TUint)zlen);
        Mem::Copy(p + KRectHead, iS.iDZ, zlen);
        iLen += KRectHead + zlen;
        iRects++;
        return KErrNone;
    }

private:
    CSlScreen& iS;
    RPointerArray<HBufC8>& iOut;
    TUint iFrame;
    TBool iKey;
    TInt iLen;
    TInt iRects;
    TInt iPiece;
};

TInt CSlScreen::DeltaGrab(TInt aLevel)
{
    TSize size = iScreen->SizeInPixels();
    TInt e = DeltaSetup(size, aLevel);
    if (e != KErrNone) return e;
    e = iScreen->CopyScreenToBitmap(iDBmp);
    iWs.Flush();
    if (e != KErrNone) return e;
    TInt stride = CFbsBitmap::ScanLineLength(iDW, EColor64K);
    TInt rowBytes = iDW * 2;
    iDBmp->LockHeap();
    const TUint8* src = (const TUint8*)iDBmp->DataAddress();
    if (stride == rowBytes) {
        Mem::Copy(iDCur, src, rowBytes * iDH);
    } else {
        for (TInt y = 0; y < iDH; y++)
            Mem::Copy(iDCur + y * rowBytes, src + y * stride, rowBytes);
    }
    iDBmp->UnlockHeap();
    return KErrNone;
}

TInt CSlScreen::Delta(TBool aFull, TInt aLevel, RPointerArray<HBufC8>& aOut)
{
    if (aLevel < 1 || aLevel > 9) aLevel = 1;
    TInt e = DeltaGrab(aLevel);
    if (e != KErrNone) return e;
    TBool key = aFull || !iDHavePrev;
    TInt first = aOut.Count();
    TSlDeltaPacker pack(*this, aOut, iDFrame + 1, key);
    TInt runY = -1, runRows = 0, runX0 = 0, runX1 = 0, rects = 0;
    TInt res = KErrNone;
    for (TInt y = 0; y < iDH && res == KErrNone; y += KBandRows) {
        TInt rows = iDH - y;
        if (rows > KBandRows) rows = KBandRows;
        TInt x0 = 0, x1 = iDW - 1;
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
    if (res == KErrNone && runY >= 0) {
        res = pack.Add(runX0, runY, runX1 - runX0 + 1, runRows);
        rects++;
    }
    if (res == KErrNone && rects > 0) res = pack.Flush(ETrue);
    if (res != KErrNone) {
        while (aOut.Count() > first) {
            delete aOut[aOut.Count() - 1];
            aOut.Remove(aOut.Count() - 1);
        }
        iDHavePrev = EFalse;
        return res;
    }
    if (rects > 0) {
        iDFrame++;
        TUint8* t = iDPrev; iDPrev = iDCur; iDCur = t;
        iDHavePrev = ETrue;
    }
    return KErrNone;
}

// ================================================================== JPEG
CSlJpeg* CSlJpeg::NewL(MSlJpegObserver& aObserver)
{
    return new (ELeave) CSlJpeg(aObserver);
}

CSlJpeg::CSlJpeg(MSlJpegObserver& aObserver)
    : CActive(EPriorityStandard), iObserver(aObserver)
{
    CActiveScheduler::Add(this);
}

CSlJpeg::~CSlJpeg()
{
    Cancel();
    delete iEncoder;
    delete iFrameData;
    delete iOut;
}

TInt CSlJpeg::Start(const CFbsBitmap* aBitmap, TInt aQuality, TInt aMaxSize)
{
    if (IsActive()) return KErrInUse;
    iBitmap = aBitmap;
    iQuality = aQuality;
    iMaxSize = aMaxSize;
    return Encode();
}

TInt CSlJpeg::Encode()
{
    delete iEncoder; iEncoder = NULL;
    delete iFrameData; iFrameData = NULL;
    delete iOut; iOut = NULL;
    TRAPD(e, {
        iEncoder = CImageEncoder::DataNewL(iOut, KJpegMime, CImageEncoder::EOptionAlwaysThread);
        iFrameData = CFrameImageData::NewL();
        TJpegImageData* jpeg = new (ELeave) TJpegImageData;
        jpeg->iSampleScheme = TJpegImageData::EColor420;
        jpeg->iQualityFactor = iQuality;
        TInt ae = iFrameData->AppendImageData(jpeg);
        if (ae != KErrNone) { delete jpeg; User::Leave(ae); }
    });
    if (e != KErrNone) {
        delete iEncoder; iEncoder = NULL;
        delete iFrameData; iFrameData = NULL;
        delete iOut; iOut = NULL;
        return e;
    }
    iEncoder->Convert(&iStatus, *iBitmap, iFrameData);
    SetActive();
    return KErrNone;
}

void CSlJpeg::RunL()
{
    TInt e = iStatus.Int();
    delete iEncoder; iEncoder = NULL;
    delete iFrameData; iFrameData = NULL;
    if (e == KErrNone && iOut && iMaxSize > 0 && iOut->Length() > iMaxSize && iQuality > 10) {
        iQuality -= 20;
        if (iQuality < 10) iQuality = 10;
        e = Encode();
        if (e == KErrNone) return;
    }
    if (e == KErrNone && iOut && iMaxSize > 0 && iOut->Length() > iMaxSize) e = KErrTooBig;
    HBufC8* out = iOut;
    iOut = NULL;
    if (e != KErrNone || !out) {
        delete out;
        iObserver.JpegDone(e != KErrNone ? e : KErrGeneral, NULL, iQuality);
        return;
    }
    iObserver.JpegDone(KErrNone, out, iQuality);
}

void CSlJpeg::DoCancel()
{
    if (iEncoder) iEncoder->Cancel();
}

TInt CSlJpeg::RunError(TInt aError)
{
    iObserver.JpegDone(aError, NULL, iQuality);
    return KErrNone;
}
