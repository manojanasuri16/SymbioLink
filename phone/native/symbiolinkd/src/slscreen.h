// slscreen.h - screen capture for symbiolinkd: the WS screen device, JPEG
// encoding through ICL (CImageEncoder, asynchronous) and the rgb565z delta
// format of docs/PROTOCOL.md ("Stream formats"), the same bytes
// _symbiolink.pyd capture_delta() produces.
#ifndef SLSCREEN_H
#define SLSCREEN_H

#include <e32base.h>
#include <w32std.h>
#include <fbs.h>
#include <zlib.h>

class CImageEncoder;
class CFrameImageData;

// ------------------------------------------------------------ the screen
class CSlScreen : public CBase
{
public:
    static CSlScreen* NewL();
    ~CSlScreen();

    TSize Size() const;
    // Copies the screen into an EColor64K bitmap owned here (reused).
    TInt Grab(CFbsBitmap*& aBitmap);
    RWsSession& Ws() { return iWs; }

    // key injection (needs SwEvent): action 0 = down+up, 1 = down, 2 = up
    TInt InjectKey(TInt aScan, TInt aAction);
    TInt SendChar(TUint aCode);
    // touch (0.7.0): screen (frame) coordinates, action 0 down, 1 move,
    // 2 up; mapped through the rotation like _symbiolink.inject_pointer
    TInt InjectPointer(TInt aX, TInt aY, TInt aAction);
    // rotation of the current screen mode, 0-3 (x 90 degrees)
    TInt Rotation() const;

    // rgb565z: appends the payloads of one update to aOut (none when the
    // screen did not change). aFull forces a keyframe.
    TInt Delta(TBool aFull, TInt aLevel, RPointerArray<HBufC8>& aOut);
    void DeltaFree();

private:
    CSlScreen() {}
    void ConstructL();
    TInt DeltaSetup(TSize aSize, TInt aLevel);
    TInt DeltaGrab(TInt aLevel);
    TBool BandSpan(TInt aY, TInt aRows, TInt& aX0, TInt& aX1);

    RWsSession iWs;
    CWsScreenDevice* iScreen;
    CFbsBitmap* iBmp;

    // delta state (same layout as _symbiolink.cpp)
    friend class TSlDeltaPacker;
    CFbsBitmap* iDBmp;
    TUint8* iDCur;
    TUint8* iDPrev;
    TUint8* iDRect;
    TUint8* iDZ;
    TUint8* iDPay;
    TInt iDZCap;
    TInt iDW, iDH;
    TBool iDHavePrev;
    TUint iDFrame;
    z_stream iDStream;
    TInt iDLevel;
};

// --------------------------------------------------- JPEG encode (async)
class MSlJpegObserver
{
public:
    // aData is owned by the observer when aErr is KErrNone
    virtual void JpegDone(TInt aErr, HBufC8* aData, TInt aQuality) = 0;
};

class CSlJpeg : public CActive
{
public:
    static CSlJpeg* NewL(MSlJpegObserver& aObserver);
    ~CSlJpeg();
    // Encodes aBitmap (must stay alive until JpegDone). aMaxSize > 0:
    // re-encodes at quality - 20 (down to 10) while the JPEG is bigger.
    TInt Start(const CFbsBitmap* aBitmap, TInt aQuality, TInt aMaxSize);
    TBool Busy() const { return IsActive(); }

private:
    CSlJpeg(MSlJpegObserver& aObserver);
    TInt Encode();
    void RunL();
    void DoCancel();
    TInt RunError(TInt aError);

    MSlJpegObserver& iObserver;
    const CFbsBitmap* iBitmap;
    CImageEncoder* iEncoder;
    CFrameImageData* iFrameData;
    HBufC8* iOut;
    TInt iQuality;
    TInt iMaxSize;
};

#endif
