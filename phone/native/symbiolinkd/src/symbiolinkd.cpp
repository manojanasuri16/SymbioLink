// symbiolinkd.exe - SymbioLink's background server (like adbd): the core SL/1
// ops in C++, with no UI and no Python, so the phone can be reached when the
// SymbioLink app is not open. Design: docs/ARCHITECTURE.md ("Background
// server: symbiolinkd"); ops: docs/PROTOCOL.md.
//
//  - started at boot by the startup list ([e7a3d601].rsc names this exe) and
//    by the app when it starts (single instance, global mutex)
//  - listens on the SL/1 TCP port (47020, or C:\Data\symbiolink_port.txt)
//    while the PyS60 app is NOT running; the moment a process with the app's
//    SID (0xE7A3D601) runs it closes its listener and client and lets the
//    app have the port; when the app exits it listens again ("hand-over")
//  - starts symbiolink_usb.exe with the relay token, so the cable works too
//    (the relay connects to 127.0.0.1:<port>, whoever listens there)
//  - brings up the saved Wi-Fi access point (C:\Data\symbiolink_ap.txt)
//    without a prompt and announces itself over UDP like the app
//  - authentication: the same files and HMAC-MD5 challenge-response as
//    phone/server/auth.py (slauth.cpp); pairing needs the app: pair.begin
//    starts it
//  - off switch: C:\Data\symbiolinkd_off.txt (checked at start and every 5 s)
//  - self-update: while symbiolink_updater.exe (SID 0xE7A3D5F9) runs and its
//    mark C:\Data\symbiolink_updating.txt exists it does not start, and a
//    running one exits within 1 s (no listener, no relay, no Wi-Fi): the
//    installer must find nothing of the package running.
//    A C:\Data\symbiolink_updating.txt left by an updater that never
//    finished (reboot) is removed, with the off switch it set.
//  - development: C:\Data\symbiolinkd_dev.txt holding a port number makes it
//    listen on that port instead, next to a running app (no hand-over, no
//    relay start, no announcements), so it can be tested without closing
//    the app
//
// Log: E:\symbiolinkd_log.txt, else C:\Data\symbiolinkd_log.txt.
// UID3 0xE7A3D5FB (UIDS.md).

#include <e32base.h>
#include <e32std.h>
#include <f32file.h>
#include <es_sock.h>
#include <in_sock.h>
#include <commdbconnpref.h>
#include <hal.h>
#include <apgcli.h>
#include <apacmdln.h>
#include <apaid.h>
#include <sysutil.h>
#include <baclipb.h>
#include <txtetext.h>
#include <e32capability.h>

#include "sljson.h"
#include "slauth.h"
#include "slscreen.h"
#include "swisilent.h"

_LIT8(KServer, "symbiolinkd 0.6.1");
_LIT(KMutexName, "symbiolinkd_E7A3D5FB");
_LIT(KLog1, "E:\\symbiolinkd_log.txt");
_LIT(KLog2, "C:\\Data\\symbiolinkd_log.txt");
_LIT(KPortFile, "C:\\Data\\symbiolink_port.txt");
_LIT(KApFile, "C:\\Data\\symbiolink_ap.txt");
_LIT(KOffFlag, "C:\\Data\\symbiolinkd_off.txt");
_LIT(KDevFile, "C:\\Data\\symbiolinkd_dev.txt");
_LIT(KBootOffFlag, "C:\\Data\\symbiolink_boot_off.txt");
_LIT(KBootAppFlag, "C:\\Data\\symbiolink_boot_app.txt");
_LIT(KRelayExe, "symbiolink_usb.exe");
_LIT(KUpdaterExe, "symbiolink_updater.exe");
_LIT(KAppExe, "SymbioLink_0xe7a3d601.exe");
_LIT(KAppPattern, "*[e7a3d601]*");
_LIT(KUpdaterPattern, "*[e7a3d5f9]*");
_LIT(KUpdatingFlag, "C:\\Data\\symbiolink_updating.txt");
const TUint KUpdaterSid = 0xE7A3D5F9;

const TUint KAppUid = 0xE7A3D601;
const TUint KSelfSid = 0xE7A3D5FB;
const TInt KDefaultPort = 47020;
const TInt KAnnouncePort = 47021;
const TInt KTickUs = 500000;
const TInt KMaxPayload = 65536;
const TInt KHeader = 16;
const TInt KReadChunk = 32768;
const TInt KBootWindowS = 120;
const TInt KAuthFailsMax = 5;
const TInt KHelloVersion = 2;
const TInt KSelfRestartS = 40;
const TInt KAppStartS = 12;

_LIT8(KNotPaired, "not paired: this PC is not paired with the phone (run 'symdb pair' and type the code the phone shows)");
_LIT8(KOldClient, "pairing required: this symdb/symcast is too old for SymbioLink 0.6 (pip install -U symbiolink), then run 'symdb pair'");
_LIT8(KRebootReason, "reboot not available: no restart API in the public S60 3rd SDKs (RStarterSession / starterclient.h is not shipped; UserHal::SwitchOff only powers off and Power::PowerDown needs the domain manager)");

// ================================================================= logging
static RFs* gFs = NULL;
static TInt gLogChoice = -1;

static TInt AppendTo(const TDesC& aPath, const TDesC8& aLine)
{
    RFile f;
    TInt err = f.Open(*gFs, aPath, EFileWrite | EFileShareAny);
    if (err == KErrNotFound)
        err = f.Create(*gFs, aPath, EFileWrite | EFileShareAny);
    if (err != KErrNone)
        return err;
    TInt pos = 0;
    f.Seek(ESeekEnd, pos);
    err = f.Write(aLine);
    f.Close();
    return err;
}

static void Log(TRefByValue<const TDesC8> aFmt, ...)
{
    if (gFs == NULL)
        return;
    TBuf8<320> line;
    TTime now;
    now.HomeTime();
    TDateTime dt = now.DateTime();
    line.Format(_L8("%02d:%02d:%02d "), dt.Hour(), dt.Minute(), dt.Second());
    VA_LIST list;
    VA_START(list, aFmt);
    TBuf8<300> body;
    body.AppendFormatList(aFmt, list);
    VA_END(list);
    line.Append(body.Left(Min(body.Length(), line.MaxLength() - line.Length() - 2)));
    line.Append(_L8("\r\n"));
    if (gLogChoice != 1 && AppendTo(KLog1, line) == KErrNone) {
        gLogChoice = 0;
        return;
    }
    if (AppendTo(KLog2, line) == KErrNone)
        gLogChoice = 1;
}

// ================================================================= helpers
static TUint32 gCrcTable[256];

static void CrcInit()
{
    for (TUint32 n = 0; n < 256; n++) {
        TUint32 c = n;
        for (TInt k = 0; k < 8; k++)
            c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        gCrcTable[n] = c;
    }
}

// IEEE 802.3 CRC32, identical to zlib.crc32: the same table code as
// _symbiolink.pyd crc32(), which the app has used on every frame since 0.4
static TUint32 Crc32(const TUint8* aData, TInt aLen)
{
    TUint32 crc = 0xFFFFFFFFu;
    for (TInt i = 0; i < aLen; i++)
        crc = gCrcTable[(crc ^ aData[i]) & 0xFF] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}

static void PutBE32(TUint8* p, TUint32 v)
{
    p[0] = (TUint8)(v >> 24); p[1] = (TUint8)(v >> 16);
    p[2] = (TUint8)(v >> 8); p[3] = (TUint8)v;
}

static TUint32 GetBE32(const TUint8* p)
{
    return ((TUint32)p[0] << 24) | ((TUint32)p[1] << 16) | ((TUint32)p[2] << 8) | p[3];
}

static TBool FileExists(const TDesC& aPath)
{
    TEntry e;
    return gFs->Entry(aPath, e) == KErrNone;
}

static TInt ReadIntFile(const TDesC& aPath, TInt aDefault)
{
    RFile f;
    if (f.Open(*gFs, aPath, EFileRead | EFileShareAny) != KErrNone)
        return aDefault;
    TBuf8<24> buf;
    TInt v = aDefault;
    if (f.Read(buf) == KErrNone) {
        TLex8 lex(buf);
        lex.SkipSpace();
        TInt n = 0;
        if (lex.Val(n) == KErrNone) v = n;
    }
    f.Close();
    return v;
}

static TInt UptimeS()
{
    TInt period = 0;
    if (HAL::Get(HAL::ENanoTickPeriod, period) != KErrNone || period <= 0)
        period = 1000;
    TInt64 us = (TInt64)User::NTickCount() * (TInt64)period;
    return (TInt)(us / 1000000);
}

static void HexUid(TDes8& aOut, TUint aValue)
{
    aOut.Format(_L8("%08x"), aValue);
}

static TInt ParseUid(const TDesC& aText, TUint& aOut)
{
    TPtrC p(aText);
    while (p.Length() && p[0] == ' ') p.Set(p.Mid(1));
    if (p.Length() > 2 && p[0] == '0' && (p[1] == 'x' || p[1] == 'X')) p.Set(p.Mid(2));
    if (p.Length() == 0 || p.Length() > 8) return KErrArgument;
    TLex lex(p);
    if (lex.Val(aOut, EHex) != KErrNone || !lex.Eos()) return KErrArgument;
    return KErrNone;
}

// Python-ish name of a process: "calcsoft.exe[10005a22]0001" -> "calcsoft"
static void ProcBase(const TDesC& aFull, TDes& aOut)
{
    TPtrC b(aFull);
    TInt at = b.Locate('[');
    if (at >= 0) b.Set(b.Left(at));
    aOut.Copy(b.Left(Min(b.Length(), aOut.MaxLength())));
    aOut.LowerCase();
    if (aOut.Length() > 4 && aOut.Right(4) == _L(".exe"))
        aOut.SetLength(aOut.Length() - 4);
}

struct TErrName { TInt iCode; const char* iText; };
static const TErrName KErrNames[] = {
    {0, "ok"}, {-1, "KErrNotFound"}, {-2, "KErrGeneral"}, {-3, "KErrCancel"},
    {-4, "KErrNoMemory"}, {-5, "KErrNotSupported"}, {-6, "KErrArgument"},
    {-9, "KErrOverflow"}, {-11, "KErrAlreadyExists"}, {-12, "KErrPathNotFound"},
    {-13, "KErrDied"}, {-14, "KErrInUse"}, {-15, "KErrServerTerminated"},
    {-16, "KErrServerBusy"}, {-18, "KErrNotReady"}, {-20, "KErrCorrupt"},
    {-21, "KErrAccessDenied"}, {-26, "KErrDiskFull"}, {-28, "KErrBadName"},
    {-33, "KErrTimedOut"}, {-46, "KErrPermissionDenied"},
    {-30471, "KSWInstErrUserCancel: cancelled"},
    {-30472, "KSWInstErrFileCorrupted: the SIS file is corrupt"},
    {-30473, "KSWInstErrInsufficientMemory: not enough space on the drive"},
    {-30474, "KSWInstErrPackageNotSupported: package not supported (wrong platform?)"},
    {-30475, "KSWInstErrSecurityFailure: certificate/capability refused (Open4All off?)"},
    {-30476, "KSWInstErrMissingDependency: a dependency is not installed"},
    {-30477, "KSWInstErrFileInUse: a file in the package is in use"},
    {-30478, "KSWInstErrGeneralError: installer error"},
    {-30479, "KSWInstErrNoRights: no rights for the operation"},
    {-30480, "KSWInstErrNetworkFailure"},
    {-30481, "KSWInstErrBusy: the installer is busy"},
    {-30482, "KSWInstErrAccessDenied: target location not accessible"},
    {-30483, "KSWInstUpgradeError: invalid upgrade (UID clash?)"},
};

static void ErrText(TInt aCode, TDes8& aOut)
{
    for (TUint i = 0; i < sizeof(KErrNames) / sizeof(KErrNames[0]); i++) {
        if (KErrNames[i].iCode == aCode) {
            aOut.Copy(TPtrC8((const TUint8*)KErrNames[i].iText));
            return;
        }
    }
    aOut.Format(_L8("error %d"), aCode);
}

// keys: name, scan code, key code (phone/devices/n79.py KEYS), sorted by name
struct TKeyDef { const char* iName; TInt iScan; TInt iCode; };
static const TKeyDef KKeys[] = {
    {"0", 0x30, 0x30}, {"1", 0x31, 0x31}, {"2", 0x32, 0x32}, {"3", 0x33, 0x33},
    {"4", 0x34, 0x34}, {"5", 0x35, 0x35}, {"6", 0x36, 0x36}, {"7", 0x37, 0x37},
    {"8", 0x38, 0x38}, {"9", 0x39, 0x39},
    {"backspace", 0x01, 0x0008}, {"call", 0xC4, 0xF862}, {"camera", 0xE3, 0xF881},
    {"clear", 0x01, 0x0008},
    {"down", 0x11, 0xF80A}, {"end", 0xC5, 0xF863}, {"focus", 0xE2, 0xF880},
    {"hash", 0x7F, 0x23},
    {"left", 0x0E, 0xF807}, {"lsk", 0xA4, 0xF842}, {"menu", 0xB4, 0xF852},
    {"right", 0x0F, 0xF808}, {"rsk", 0xA5, 0xF843}, {"select", 0xA7, 0xF845},
    {"star", 0x2A, 0x2A}, {"up", 0x10, 0xF809},
    {"voldown", 0xA3, 0xF841}, {"volup", 0xA2, 0xF840},
};
static const TInt KKeyCount = sizeof(KKeys) / sizeof(KKeys[0]);

// processes proc.kill refuses without force (handlers.py CORE_PROCS)
static const char* KCoreProcs[] = {
    "ekern", "efile", "estart", "domainsrv", "starter", "sysap", "ewsrv",
    "fbserv", "c32exe", "etelserver", "esock", "sysstatemgr", "ssmserver",
    "apsrv", "phone", "avkon", "akncapserver", "swinstsvrui",
    "sisregistryserver", "installserver", "iaupdater", "centralrepositorysrv",
    "msexe", "rfs", "symbiolinkd",
};

struct TRmModel { const char* iRm; const char* iModel; };
static const TRmModel KModels[] = {
    {"RM-348", "Nokia N79"}, {"RM-313", "Nokia N82"}, {"RM-159", "Nokia N95"},
    {"RM-320", "Nokia N95 8GB"}, {"RM-346", "Nokia E71"}, {"RM-235", "Nokia N78"},
    {"RM-333", "Nokia N85"}, {"RM-247", "Nokia N96"}, {"RM-133", "Nokia N73"},
    {"RM-244", "Nokia E51"}, {"RM-243", "Nokia 6120 classic"},
};

static TBool HasCap(TCapability aCap)
{
    return RProcess().HasCapability(aCap);
}

// Live process with SID aSid (name pattern narrows the search)?
static TBool ProcessRunning(const TDesC& aPattern, TUint aSid)
{
    TFindProcess find(aPattern);
    TFullName name;
    while (find.Next(name) == KErrNone) {
        RProcess p;
        if (p.Open(find) != KErrNone) continue;
        TBool live = p.ExitType() == EExitPending && (TUint)p.SecureId().iId == aSid;
        p.Close();
        if (live) return ETrue;
    }
    return EFalse;
}

static TBool UpdaterRunning()
{
    return ProcessRunning(KUpdaterPattern, KUpdaterSid);
}

// A self-update is under way: the updater runs and its mark is there (it
// removes the mark before it starts the app and this exe again).
static TBool Updating()
{
    return gFs && FileExists(KUpdatingFlag) && UpdaterRunning();
}

static TInt StartExe(const TDesC& aExe, const TDesC& aArgs)
{
    RProcess p;
    TInt e = p.Create(aExe, aArgs);
    if (e == KErrNone) {
        p.Resume();
        p.Close();
    }
    return e;
}

static TInt StartAppUid(TUint aUid)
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
            TInt e2 = StartExe(info->iFullName, KNullDesC);
            if (e2 == KErrNone) e = KErrNone;
        }
    }
    delete info;
    ls.Close();
    if (e != KErrNone && aUid == KAppUid)
        e = StartExe(KAppExe, KNullDesC);
    return e;
}

// package UID of a SIS file (Symbian 9: UID1 0x10201A7A, UID3 = package)
static TInt SisUid(const TDesC& aPath, TUint& aUid)
{
    RFile f;
    TInt e = f.Open(*gFs, aPath, EFileRead | EFileShareReadersOnly);
    if (e != KErrNone) return e;
    TBuf8<12> h;
    e = f.Read(h, 12);
    f.Close();
    if (e != KErrNone) return e;
    if (h.Length() < 12 || h[0] != 0x7a || h[1] != 0x1a || h[2] != 0x20 || h[3] != 0x10)
        return KErrCorrupt;
    aUid = h[8] | (h[9] << 8) | (h[10] << 16) | ((TUint)h[11] << 24);
    return KErrNone;
}

// ======================================================== clipboard
static TInt ClipGet(HBufC*& aOut)
{
    aOut = NULL;
    TInt e;
    TRAP(e, {
        CClipboard* cb = CClipboard::NewForReadingLC(*gFs);
        CPlainText* text = CPlainText::NewL();
        CleanupStack::PushL(text);
        text->PasteFromStoreL(cb->Store(), cb->StreamDictionary(), 0);
        TInt len = text->DocumentLength();
        if (len > 16384) len = 16384;
        aOut = HBufC::NewL(len > 0 ? len : 1);
        TPtr p = aOut->Des();
        if (len > 0) text->Extract(p, 0, len);
        CleanupStack::PopAndDestroy(2, cb);
    });
    if (e == KErrNotFound || e == KErrPathNotFound || e == KErrEof) {
        delete aOut;
        aOut = HBufC::New(1);
        e = aOut ? KErrNone : KErrNoMemory;
    }
    if (e != KErrNone) { delete aOut; aOut = NULL; return e; }
    TPtr p = aOut->Des();
    for (TInt i = 0; i < p.Length(); i++)
        if (p[i] == 0x2029 || p[i] == 0x2028) p[i] = '\n';
    return KErrNone;
}

static TInt ClipSet(const TDesC& aText)
{
    TInt e;
    TRAP(e, {
        HBufC* buf = aText.AllocLC();
        TPtr p = buf->Des();
        for (TInt i = 0; i < p.Length(); i++)
            if (p[i] == '\n') p[i] = CEditableText::EParagraphDelimiter;
        CClipboard* cb = CClipboard::NewForWritingLC(*gFs);
        CPlainText* text = CPlainText::NewL();
        CleanupStack::PushL(text);
        text->InsertL(0, *buf);
        text->CopyToStoreL(cb->Store(), cb->StreamDictionary(), 0, text->DocumentLength());
        cb->CommitL();
        CleanupStack::PopAndDestroy(3, buf);
    });
    return e;
}

// ================================================================ classes
class CServer;
class CConn;

class CSender : public CActive
{
public:
    CSender(CConn& aConn, RSocket& aSock) : CActive(EPriorityStandard), iConn(aConn), iSock(aSock)
        { CActiveScheduler::Add(this); }
    ~CSender() { Cancel(); iQueue.ResetAndDestroy(); }
    TInt Queue(HBufC8* aFrame);     // takes ownership (deletes on error)
    TBool Idle() const { return !IsActive() && iQueue.Count() == 0; }
    TInt Pending() const { return iQueue.Count(); }
private:
    void Kick();
    void RunL();
    void DoCancel() { iSock.CancelWrite(); }
    CConn& iConn;
    RSocket& iSock;
    RPointerArray<HBufC8> iQueue;
};

class CConnTimer : public CTimer
{
public:
    CConnTimer(CConn& aConn) : CTimer(EPriorityStandard), iConn(aConn) {}
    void ConstructL() { CTimer::ConstructL(); CActiveScheduler::Add(this); }
    void RunL();
private:
    CConn& iConn;
};

enum TAfter { EAfterNone, EAfterSelfUpdate };
enum TJpegFor { EJpegNone, EJpegStream, EJpegFrame, EJpegCapture };

class CConn : public CActive, public MSlJpegObserver
{
public:
    static CConn* NewL(CServer& aSrv, RSocket& aSock);
    ~CConn();
    void Start();
    void Drained();
    void SendFailed(TInt aErr);
    void StreamStep();
    void JpegDone(TInt aErr, HBufC8* aData, TInt aQuality);
    TBool Authed() const { return iAuthed; }
    TBool Dead() const { return iDead; }

private:
    CConn(CServer& aSrv) : CActive(EPriorityStandard), iSrv(aSrv) { CActiveScheduler::Add(this); }
    void ConstructL(RSocket& aSock);
    void RunL();
    void DoCancel() { iSock.CancelRecv(); }
    void Close(const TDesC8& aWhy);
    void Arm();
    void Parse();
    void OnFrame(TInt aType, TUint aSeq, const TDesC8& aPayload);
    void OnRequest(TUint aSeq, const TDesC8& aPayload);
    void Dispatch(TUint aSeq, const TDesC8& aOp, const CJson& aArgs);
    TBool AuthGate(TUint aSeq, const TDesC8& aOp, const CJson& aArgs);

    // replies
    void SendFrame(TInt aType, TUint aSeq, const TDesC8& aPayload);
    void SendJson(TInt aType, TUint aSeq, TJsonW& aW);
    void Err(TUint aSeq, const TDesC8& aText);
    void ErrFmt(TUint aSeq, TRefByValue<const TDesC8> aFmt, ...);
    void SendData(TUint aSeq, const TDesC8& aData);

    // ops
    void OpHello(TUint aSeq, const CJson& aArgs);
    void OpAuth(TUint aSeq, const CJson& aArgs);
    void OpPairList(TUint aSeq);
    void OpInfo(TUint aSeq);
    void OpCaps(TUint aSeq);
    void OpFsList(TUint aSeq, const CJson& aArgs);
    void OpFsRead(TUint aSeq, const CJson& aArgs);
    void OpFsWrite(TUint aSeq, const CJson& aArgs);
    void OpFsWriteEnd(TUint aSeq, const CJson& aArgs);
    void OpFsMkdir(TUint aSeq, const CJson& aArgs);
    void OpFsRm(TUint aSeq, const CJson& aArgs);
    void OpScreenFrame(TUint aSeq, const CJson& aArgs, TBool aCapture);
    void OpStream(TUint aSeq, const CJson& aArgs);
    void OpStreamStop(TUint aSeq);
    void OpKey(TUint aSeq, const CJson& aArgs);
    void OpTouch(TUint aSeq, const TDesC8& aOp, const CJson& aArgs);
    void OpText(TUint aSeq, const CJson& aArgs);
    void OpInstall(TUint aSeq, const CJson& aArgs);
    void OpUninstall(TUint aSeq, const CJson& aArgs);
    void OpAppList(TUint aSeq);
    void OpAppStart(TUint aSeq, const CJson& aArgs);
    void OpProcList(TUint aSeq);
    void OpProcKill(TUint aSeq, const CJson& aArgs);
    void OpLogRead(TUint aSeq, const CJson& aArgs);
    void OpLogList(TUint aSeq);
    void OpBootstart(TUint aSeq, const CJson& aArgs);
    void OpClipGet(TUint aSeq);
    void OpClipSet(TUint aSeq, const CJson& aArgs);
    void OpAppPy(TUint aSeq);

    void WriteAuthFields(TJsonW& aW, const CJson& aArgs);
    void StreamEnd(TBool aErr, TInt aCode);
    void PumpRead();
    TInt FindApp(const CJson& aArgs, TUint& aUid, TDes8& aWhy);

    CServer& iSrv;
    RSocket iSock;
    TBool iSockOpen;
    TBool iDead;
    CSender* iSender;
    CConnTimer* iTimer;
    CSlJpeg* iJpeg;
    TBuf8<4096> iRx;
    TSockXfrLength iRxLen;
    TUint8* iIn;
    TInt iInLen;
    TInt iInCap;
    TJsonW iW;

    // session (auth.py Auth.session)
    TBool iAuthed;
    TBool iTrusted;
    TBool iOldClient;
    TInt iFrames;
    TInt iFails;
    TBuf8<32> iChallenge;
    TBuf8<32> iPcId;
    TBuf8<8> iVia;

    // upload
    RFile iUp;
    TBool iUpOpen;
    TInt iUpGot;
    TInt iUpWant;
    TFileName iUpPath;

    // fs.read stream
    RFile iRd;
    TBool iRdOpen;
    TInt iRdLeft;
    TUint iRdSeq;

    // screen stream
    TBool iStreaming;
    TUint iStSeq;
    TBool iStRgb;
    TInt iStQuality;
    TInt iStInterval;
    TInt iStMax;
    TInt iStFrames;
    TBool iStKey;
    TBool iStBusy;
    TInt iStIdleUs;
    TTime iStLast;
    TJpegFor iJpegFor;
    TUint iJpegSeq;
    TInt iJpegW;
    TInt iJpegH;

    TAfter iAfter;
    TFileName iAfterPath;
    TUint iAfterDrive;
};

class CServer : public CActive
{
public:
    static CServer* NewL();
    ~CServer();
    void StartL();

    void ConnDead(CConn* aConn);
    CSlAuth& Auth() { return *iAuth; }
    CSlScreen& Screen() { return *iScreen; }
    RSocketServ& Ss() { return iSs; }
    TInt Port() const { return iPort; }
    TInt StartUptime() const { return iStartUptime; }
    const TDesC8& Model() const { return iModel; }
    const TDesC& SwVersion() const { return iSw; }
    void StartRelay();
    TInt StartApp(TBool aForce);
    void Quit(const TDesC8& aWhy);
    TBool ConnUp() const { return iConnUp; }

private:
    CServer() : CActive(EPriorityStandard) { CActiveScheduler::Add(this); }
    void ConstructL();
    void RunL();
    void DoCancel();
    TInt OpenListener();
    void CloseListener();
    void ArmAccept();
    void Yield();
    void Announce();
    void StartWifi();
    static TInt TickCb(TAny* aSelf);
    static TInt ReapCb(TAny* aSelf);
    void Tick();

    friend class CWifi;
    RSocketServ iSs;
    RConnection iConn;
    TBool iConnOpen;
    TBool iConnUp;
    TBool iConnStarting;
    TRequestStatus iConnStatus;
    CActive* iWifi;
    RSocket iListen;
    TBool iListening;
    RSocket iBlank;
    TBool iBlankOpen;
    RSocket iUdp;
    TBool iUdpOpen;
    CConn* iClient;
    RPointerArray<CConn> iDeadConns;
    CPeriodic* iTick;
    CAsyncCallBack* iReaper;
    CSlScreen* iScreen;
    CSlAuth* iAuth;
    TInt iPort;
    TBool iYielded;
    TInt iTicks;
    TInt iStartUptime;
    TBuf8<64> iModel;
    TBuf<KSysUtilVersionTextLength> iSw;
    TInt iLastAppStart;
    TInt iWifiNextTry;
    TInt iWifiFails;
    TBool iDev;
    TBool iAddrLogged;
    void LogAddresses();
};

// Wi-Fi bring-up: RConnection::Start with the saved IAP, no prompt.
class CWifi : public CActive
{
public:
    CWifi(CServer& aSrv) : CActive(EPriorityStandard), iSrv(aSrv) { CActiveScheduler::Add(this); }
    ~CWifi() { Cancel(); }
    void Start(TInt aIap)
    {
        iPref.SetIapId((TUint32)aIap);
        iPref.SetDialogPreference(ECommDbDialogPrefDoNotPrompt);
        iSrv.iConn.Start(iPref, iStatus);
        SetActive();
    }
private:
    void RunL()
    {
        iSrv.iConnStarting = EFalse;
        if (iStatus.Int() == KErrNone) {
            iSrv.iConnUp = ETrue;
            iSrv.iWifiFails = 0;
            Log(_L8("wifi: access point up"));
        } else {
            // back off 1, 2, 4, 8, 16 min: a failing start may make the phone
            // show its own WLAN note (e.g. Offline profile)
            TInt n = iSrv.iWifiFails < 4 ? iSrv.iWifiFails : 4;
            iSrv.iWifiFails++;
            Log(_L8("wifi: start failed %d, retry in %d min"), iStatus.Int(), 1 << n);
            iSrv.iConn.Close();
            iSrv.iConnOpen = EFalse;
            iSrv.iWifiNextTry = iSrv.iTicks + (120 << n);
        }
    }
    void DoCancel() { iSrv.iConn.Stop(); }
    CServer& iSrv;
    TCommDbConnPref iPref;
};

// ================================================================ CSender
TInt CSender::Queue(HBufC8* aFrame)
{
    TInt e = iQueue.Append(aFrame);
    if (e != KErrNone) { delete aFrame; return e; }
    Kick();
    return KErrNone;
}

void CSender::Kick()
{
    if (IsActive() || iQueue.Count() == 0) return;
    iSock.Write(*iQueue[0], iStatus);
    SetActive();
}

void CSender::RunL()
{
    TInt e = iStatus.Int();
    if (iQueue.Count()) {
        delete iQueue[0];
        iQueue.Remove(0);
    }
    if (e != KErrNone) {
        iConn.SendFailed(e);
        return;
    }
    if (iQueue.Count()) { Kick(); return; }
    iConn.Drained();
}

void CConnTimer::RunL()
{
    iConn.StreamStep();
}

// ================================================================== CConn
CConn* CConn::NewL(CServer& aSrv, RSocket& aSock)
{
    CConn* self = new (ELeave) CConn(aSrv);
    CleanupStack::PushL(self);
    self->ConstructL(aSock);
    CleanupStack::Pop(self);
    return self;
}

void CConn::ConstructL(RSocket& aSock)
{
    iSock = aSock;              // takes over the accepted handle
    iSockOpen = ETrue;
    iSender = new (ELeave) CSender(*this, iSock);
    iTimer = new (ELeave) CConnTimer(*this);
    iTimer->ConstructL();
    iJpeg = CSlJpeg::NewL(*this);
    iInCap = KHeader + KMaxPayload + 4096;
    iIn = (TUint8*)User::AllocL(iInCap);
    iSrv.Auth().RandomHex(iChallenge, 16);
    iVia.Copy(_L8("tcp"));
    iStIdleUs = 30000;
}

CConn::~CConn()
{
    Cancel();
    delete iTimer;
    delete iJpeg;
    delete iSender;
    if (iUpOpen) iUp.Close();
    if (iRdOpen) iRd.Close();
    if (iStreaming) iSrv.Screen().DeltaFree();
    if (iSockOpen) iSock.Close();
    User::Free(iIn);
    iW.Close();
}

void CConn::Start()
{
    Arm();
}

void CConn::Arm()
{
    if (iDead || IsActive()) return;
    iRx.Zero();
    iSock.RecvOneOrMore(iRx, 0, iStatus, iRxLen);
    SetActive();
}

void CConn::Close(const TDesC8& aWhy)
{
    if (iDead) return;
    iDead = ETrue;
    Log(_L8("client closed: %S"), &aWhy);
    iTimer->Cancel();
    iJpeg->Cancel();
    iSender->Cancel();
    Cancel();
    if (iStreaming) { iStreaming = EFalse; iSrv.Screen().DeltaFree(); }
    if (iSockOpen) { iSock.Close(); iSockOpen = EFalse; }
    iSrv.ConnDead(this);
}

void CConn::SendFailed(TInt aErr)
{
    TBuf8<32> why;
    why.Format(_L8("send failed %d"), aErr);
    Close(why);
}

void CConn::RunL()
{
    TInt e = iStatus.Int();
    if (e != KErrNone) {
        TBuf8<32> why;
        why.Format(_L8("recv %d"), e);
        Close(why);
        return;
    }
    iSrv.Auth().Stir((TUint)iRx.Length() ^ User::FastCounter());
    if (iInLen + iRx.Length() > iInCap) { Close(_L8("input overflow")); return; }
    Mem::Copy(iIn + iInLen, iRx.Ptr(), iRx.Length());
    iInLen += iRx.Length();
    Parse();
    if (!iDead) Arm();
}

void CConn::Parse()
{
    TInt at = 0;
    while (!iDead && iInLen - at >= KHeader) {
        const TUint8* h = iIn + at;
        if (h[0] != 'S' || h[1] != 'L') { Close(_L8("not an SL/1 stream")); return; }
        if (h[2] != 1) { Close(_L8("unsupported protocol version")); return; }
        TInt type = h[3];
        TUint seq = GetBE32(h + 4);
        TUint32 size = GetBE32(h + 8);
        TUint32 crc = GetBE32(h + 12);
        if (size > (TUint32)KMaxPayload) { Close(_L8("payload too large")); return; }
        if (iInLen - at < KHeader + (TInt)size) break;
        if (Crc32(h + KHeader, size) != crc) { Close(_L8("CRC mismatch")); return; }
        iFrames++;
        OnFrame(type, seq, TPtrC8(h + KHeader, size));
        at += KHeader + size;
    }
    if (iDead) return;
    if (at > 0) {
        Mem::Copy(iIn, iIn + at, iInLen - at);
        iInLen -= at;
    }
}

void CConn::SendFrame(TInt aType, TUint aSeq, const TDesC8& aPayload)
{
    if (iDead) return;
    if (aPayload.Length() > KMaxPayload) {
        // a reply that does not fit one frame becomes an error on its seq
        if (aType != 3) Err(aSeq, _L8("reply too large for one SL/1 frame"));
        return;
    }
    HBufC8* f = HBufC8::New(KHeader + aPayload.Length());
    if (!f) { Close(_L8("no memory for a frame")); return; }
    TPtr8 p = f->Des();
    p.SetLength(KHeader);
    TUint8* h = (TUint8*)p.Ptr();
    h[0] = 'S'; h[1] = 'L'; h[2] = 1; h[3] = (TUint8)aType;
    PutBE32(h + 4, aSeq);
    PutBE32(h + 8, aPayload.Length());
    PutBE32(h + 12, Crc32(aPayload.Ptr(), aPayload.Length()));
    p.Append(aPayload);
    if (iSender->Queue(f) != KErrNone) Close(_L8("send queue full"));
}

void CConn::SendJson(TInt aType, TUint aSeq, TJsonW& aW)
{
    if (aW.Error() != KErrNone) { Err(aSeq, _L8("out of memory building the reply")); return; }
    SendFrame(aType, aSeq, aW.Des());
}

void CConn::Err(TUint aSeq, const TDesC8& aText)
{
    TJsonW w;
    w.BeginObj();
    w.KStr8(_L8("error"), aText);
    w.EndObj();
    if (w.Error() == KErrNone) SendFrame(3, aSeq, w.Des());
    w.Close();
}

void CConn::ErrFmt(TUint aSeq, TRefByValue<const TDesC8> aFmt, ...)
{
    TBuf8<400> t;
    VA_LIST list;
    VA_START(list, aFmt);
    t.AppendFormatList(aFmt, list);
    VA_END(list);
    Err(aSeq, t);
}

void CConn::SendData(TUint aSeq, const TDesC8& aData)
{
    TInt at = 0;
    if (aData.Length() == 0) { SendFrame(2, aSeq, KNullDesC8); return; }
    while (at < aData.Length() && !iDead) {
        TInt n = Min(KMaxPayload, aData.Length() - at);
        SendFrame(2, aSeq, aData.Mid(at, n));
        at += n;
    }
}

void CConn::OnFrame(TInt aType, TUint aSeq, const TDesC8& aPayload)
{
    if (aType == 0) { OnRequest(aSeq, aPayload); return; }
    if (aType == 2) {
        if (!iAuthed) { Err(aSeq, iOldClient ? KOldClient() : KNotPaired()); return; }
        if (!iUpOpen) { Err(aSeq, _L8("no upload in progress")); return; }
        TInt e = iUp.Write(aPayload);
        if (e != KErrNone) {
            ErrFmt(aSeq, _L8("write failed: %d"), e);
            iUp.Close();
            iUpOpen = EFalse;
            return;
        }
        iUpGot += aPayload.Length();
        return;
    }
    if (aType == 4 || aType == 5) {
        // port forwarding (tunnel.py) lives in the app
        return;
    }
    Err(aSeq, _L8("unexpected frame"));
}

void CConn::OnRequest(TUint aSeq, const TDesC8& aPayload)
{
    CJson* msg = CJson::Parse(aPayload);
    if (!msg || msg->Type() != CJson::EObj) {
        delete msg;
        Err(aSeq, _L8("bad request: not a JSON object"));
        return;
    }
    const CJson* opv = msg->Get(_L8("op"));
    if (!opv || opv->Type() != CJson::EStr || !opv->iStr || opv->iStr->Length() > 40) {
        delete msg;
        Err(aSeq, _L8("bad request: no op"));
        return;
    }
    TBuf8<40> op;
    op.Copy(*opv->iStr);
    const CJson* args = msg->Get(_L8("args"));
    CJson* empty = NULL;
    if (!args || args->Type() != CJson::EObj) {
        empty = CJson::Parse(_L8("{}"));
        args = empty;
    }
    if (!args) { delete msg; Err(aSeq, _L8("out of memory")); return; }
    if (!AuthGate(aSeq, op, *args)) {
        TRAPD(e, Dispatch(aSeq, op, *args));
        if (e != KErrNone) ErrFmt(aSeq, _L8("%S failed: %d"), &op, e);
    }
    delete empty;
    delete msg;
}

// ------------------------------------------------------------------ auth
void CConn::WriteAuthFields(TJsonW& aW, const CJson& aArgs)
{
    CSlAuth& a = iSrv.Auth();
    a.LoadKeys();
    TBuf8<40> pc;
    pc.Copy(aArgs.Str(_L8("pc_id")).Left(40));
    pc.LowerCase();
    TBuf8<40> key, name;
    TBool known = CSlAuth::CleanId(pc, 32) && a.KeyFor(pc, key, name) == KErrNone;
    aW.Key(_L8("auth"));
    aW.BeginObj();
    aW.KStr8(_L8("state"), iAuthed ? _L8("ok") : _L8("required"));
    aW.KStr8(_L8("phone_id"), a.PhoneId());
    aW.KStr8(_L8("challenge"), iChallenge);
    aW.KInt(_L8("paired"), known ? 1 : 0);
    aW.KInt(_L8("trusted"), iTrusted ? 1 : 0);
    aW.KStr8(_L8("via"), iVia);
    aW.Key(_L8("methods")); aW.BeginArr(); aW.Str8(_L8("hmac-md5")); aW.EndArr();
    aW.KStr8(_L8("pairing"), _L8("spake2-modp2048-md5"));
    aW.EndObj();
}

// Returns ETrue when the frame was answered here (hello, auth ops, refusal).
TBool CConn::AuthGate(TUint aSeq, const TDesC8& aOp, const CJson& aArgs)
{
    if (aOp == _L8("hello")) { OpHello(aSeq, aArgs); return ETrue; }
    if (aOp == _L8("link.relay")) {
        // only as the very first frame (symbiolink_usb.exe sends it before
        // any byte from the cable); no reply
        TBuf8<64> tok;
        tok.Copy(aArgs.Str(_L8("token")).Left(64));
        if (iFrames <= 1 && iSrv.Auth().RelayToken().Length() > 0 &&
                CSlAuth::Same(tok, iSrv.Auth().RelayToken())) {
            iTrusted = ETrue;
            iAuthed = ETrue;
            iVia.Copy(_L8("usb"));
            Log(_L8("auth: USB relay session (trusted)"));
        } else {
            Log(_L8("auth: link.relay refused (late or wrong token)"));
        }
        return ETrue;
    }
    if (aOp == _L8("auth")) { OpAuth(aSeq, aArgs); return ETrue; }
    if (aOp == _L8("pair.begin") || aOp == _L8("pair.exchange") || aOp == _L8("pair.confirm")) {
        TInt e = iSrv.StartApp(EFalse);
        TPtrC8 how(e == KErrNone ? _L8("starting") : _L8("not starting (start it on the phone)"));
        ErrFmt(aSeq, _L8("pairing is done by the SymbioLink app, which is %S now (the background "
                         "server symbiolinkd has no pairing): run 'symdb pair' again in ~%d s"),
               &how, KAppStartS);
        return ETrue;
    }
    if (!iAuthed) {
        Err(aSeq, iOldClient ? KOldClient() : KNotPaired());
        return ETrue;
    }
    if (aOp == _L8("pair.list")) { OpPairList(aSeq); return ETrue; }
    if (aOp == _L8("pair.forget")) {
        Err(aSeq, _L8("pair.forget: use the SymbioLink app (Options > Paired PCs), or "
                      "'symdb daemon app' first"));
        return ETrue;
    }
    return EFalse;
}

void CConn::OpHello(TUint aSeq, const CJson& aArgs)
{
    if (!iAuthed && aArgs.Int(_L8("hello"), 1) < KHelloVersion) {
        iOldClient = ETrue;
        Err(aSeq, KOldClient);
        return;
    }
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.KInt(_L8("proto"), 1);
    iW.KStr8(_L8("server"), KServer);
    if (iAuthed) {
        // the same object info returns, and the same object caps returns
        iW.Key(_L8("device"));
        OpInfo(KMaxTUint);        // writes into iW (see OpInfo)
        iW.Key(_L8("caps"));
        OpCaps(KMaxTUint);
    } else {
        iW.Key(_L8("device"));
        iW.BeginObj();
        iW.KStr8(_L8("model"), iSrv.Model());
        iW.EndObj();
    }
    iW.KInt(_L8("hello"), KHelloVersion);
    WriteAuthFields(iW, aArgs);
    iW.KBool(_L8("daemon"), ETrue);
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpAuth(TUint aSeq, const CJson& aArgs)
{
    CSlAuth& a = iSrv.Auth();
    if (iFails >= KAuthFailsMax) { Err(aSeq, _L8("too many failed attempts on this connection")); return; }
    TBuf8<40> pc, nonce, mac;
    pc.Copy(aArgs.Str(_L8("pc_id")).Left(40)); pc.LowerCase();
    nonce.Copy(aArgs.Str(_L8("nonce")).Left(40)); nonce.LowerCase();
    mac.Copy(aArgs.Str(_L8("mac")).Left(40)); mac.LowerCase();
    if (!CSlAuth::CleanId(pc, 32) || !CSlAuth::CleanId(nonce, 32)) {
        Err(aSeq, _L8("bad id"));
        return;
    }
    TBuf8<32> challenge(iChallenge);
    a.RandomHex(iChallenge, 16);             // one challenge per attempt
    a.LoadKeys();
    TBuf8<40> key, name;
    if (a.KeyFor(pc, key, name) != KErrNone) {
        iFails++;
        Err(aSeq, KNotPaired);
        return;
    }
    TBuf8<32> want, answer;
    a.AuthMacs(key, challenge, nonce, pc, want, answer);
    if (!CSlAuth::Same(mac, want)) {
        iFails++;
        Log(_L8("auth: wrong MAC from %S"), &pc);
        Err(aSeq, _L8("authentication failed: the pairing key does not match (pair again: symdb pair)"));
        return;
    }
    iAuthed = ETrue;
    iPcId.Copy(pc);
    Log(_L8("auth: %S (%S) authenticated"), &name, &pc);
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.KStr8(_L8("mac"), answer);
    iW.KStr8(_L8("phone_id"), a.PhoneId());
    iW.KStr8(_L8("name"), name);
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpPairList(TUint aSeq)
{
    CSlAuth& a = iSrv.Auth();
    a.LoadKeys();
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.Key(_L8("pcs"));
    iW.BeginArr();
    for (TInt i = 0; i < a.KeyCount(); i++) {
        iW.BeginObj();
        iW.KStr8(_L8("pc_id"), a.PcIdAt(i));
        iW.KStr8(_L8("name"), a.NameAt(i));
        iW.KBool(_L8("self"), a.PcIdAt(i) == iPcId);
        iW.EndObj();
    }
    iW.EndArr();
    iW.KStr8(_L8("phone_id"), a.PhoneId());
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

// --------------------------------------------------------------- dispatch
void CConn::Dispatch(TUint aSeq, const TDesC8& aOp, const CJson& aArgs)
{
    if (aOp == _L8("caps")) {
        iW.Reset(); iW.BeginObj(); iW.Key(_L8("caps")); OpCaps(KMaxTUint); iW.EndObj();
        SendJson(1, aSeq, iW);
    }
    else if (aOp == _L8("info")) { iW.Reset(); OpInfo(KMaxTUint); SendJson(1, aSeq, iW); }
    else if (aOp == _L8("fs.list")) OpFsList(aSeq, aArgs);
    else if (aOp == _L8("fs.read")) OpFsRead(aSeq, aArgs);
    else if (aOp == _L8("fs.write")) OpFsWrite(aSeq, aArgs);
    else if (aOp == _L8("fs.write.end")) OpFsWriteEnd(aSeq, aArgs);
    else if (aOp == _L8("fs.mkdir")) OpFsMkdir(aSeq, aArgs);
    else if (aOp == _L8("fs.rm")) OpFsRm(aSeq, aArgs);
    else if (aOp == _L8("screen.frame")) OpScreenFrame(aSeq, aArgs, EFalse);
    else if (aOp == _L8("screen.capture")) OpScreenFrame(aSeq, aArgs, ETrue);
    else if (aOp == _L8("screen.stream")) OpStream(aSeq, aArgs);
    else if (aOp == _L8("screen.stream.stop")) OpStreamStop(aSeq);
    else if (aOp == _L8("screen.stream.key")) {
        iStKey = ETrue;
        iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue);
        iW.KBool(_L8("streaming"), iStreaming); iW.EndObj();
        SendJson(1, aSeq, iW);
    }
    else if (aOp == _L8("input.key")) OpKey(aSeq, aArgs);
    else if (aOp == _L8("input.text")) OpText(aSeq, aArgs);
    else if (aOp == _L8("input.touch") || aOp == _L8("input.tap")
             || aOp == _L8("input.swipe")) OpTouch(aSeq, aOp, aArgs);
    else if (aOp == _L8("pkg.install")) OpInstall(aSeq, aArgs);
    else if (aOp == _L8("pkg.uninstall")) OpUninstall(aSeq, aArgs);
    else if (aOp == _L8("app.list")) OpAppList(aSeq);
    else if (aOp == _L8("app.start")) OpAppStart(aSeq, aArgs);
    else if (aOp == _L8("proc.list")) OpProcList(aSeq);
    else if (aOp == _L8("proc.kill")) OpProcKill(aSeq, aArgs);
    else if (aOp == _L8("log.read")) OpLogRead(aSeq, aArgs);
    else if (aOp == _L8("log.list")) OpLogList(aSeq);
    else if (aOp == _L8("sys.reboot")) Err(aSeq, KRebootReason);
    else if (aOp == _L8("sys.bootstart")) OpBootstart(aSeq, aArgs);
    else if (aOp == _L8("clip.get")) OpClipGet(aSeq);
    else if (aOp == _L8("clip.set")) OpClipSet(aSeq, aArgs);
    else if (aOp == _L8("app.py")) OpAppPy(aSeq);
    else
        ErrFmt(aSeq, _L8("unknown op '%S' (the background server symbiolinkd has the core ops "
                         "only; 'symdb daemon app' starts the full SymbioLink app)"), &aOp);
}

// ------------------------------------------------------------ info, caps
// Writes the info object into iW (aSeq unused: also used inside hello).
void CConn::OpInfo(TUint)
{
    TInt w = 0, h = 0, ramFree = 0, ramTotal = 0, pen = 0;
    TSize s = iSrv.Screen().Size();     // current rotation (0.7.0)
    w = s.iWidth; h = s.iHeight;
    if (w <= 0 || h <= 0) {
        HAL::Get(HALData::EDisplayXPixels, w);
        HAL::Get(HALData::EDisplayYPixels, h);
    }
    if (HAL::Get(HALData::EPen, pen) != KErrNone) pen = 0;
    HAL::Get(HALData::EMemoryRAMFree, ramFree);
    HAL::Get(HALData::EMemoryRAM, ramTotal);
    iW.BeginObj();
    iW.KStr8(_L8("model"), iSrv.Model());
    iW.KStr8(_L8("platform"), _L8("S60 3rd Edition"));
    iW.KStr(_L8("os_version"), iSrv.SwVersion());
    iW.Key(_L8("screen")); iW.BeginObj();
    iW.KInt(_L8("width"), w); iW.KInt(_L8("height"), h);
    iW.KInt(_L8("rotation"), iSrv.Screen().Rotation() * 90);
    iW.KBool(_L8("touch"), pen != 0);
    iW.EndObj();
    iW.Key(_L8("memory")); iW.BeginObj();
    iW.KInt(_L8("ram_free"), ramFree); iW.KInt(_L8("ram_total"), ramTotal);
    iW.EndObj();
    iW.Key(_L8("native")); iW.BeginObj();
    iW.KBool(_L8("loaded"), ETrue); iW.Key(_L8("error")); iW.Null();
    iW.EndObj();
    iW.KStr8(_L8("profile"), _L8("n79"));
    iW.KInt(_L8("uptime_s"), UptimeS());
    iW.KBool(_L8("started_at_boot"), iSrv.StartUptime() >= 0 && iSrv.StartUptime() < KBootWindowS);
    iW.KStr8(_L8("server_kind"), _L8("daemon"));
    iW.EndObj();
}

static void CapState(TJsonW& aW, const TDesC8& aName, const TDesC8& aState, const TDesC8& aDetail)
{
    aW.Key(aName);
    aW.BeginObj();
    aW.KStr8(_L8("state"), aState);
    aW.KStr8(_L8("detail"), aDetail);
    aW.EndObj();
}

static void CapNeed(TJsonW& aW, const TDesC8& aName, TCapability aCap, const TDesC8& aCapName,
                    const TDesC8& aWhat)
{
    if (HasCap(aCap)) { CapState(aW, aName, _L8("ok"), aWhat); return; }
    TBuf8<120> d;
    d.Format(_L8("process lacks %S (reinstall the SIS on an Open4All phone)"), &aCapName);
    CapState(aW, aName, _L8("blocked"), d);
}

void CConn::OpCaps(TUint)
{
    iW.BeginObj();
    iW.Key(_L8("screen")); iW.BeginObj();
    iW.KStr8(_L8("state"), _L8("ok"));
    iW.KStr8(_L8("detail"), _L8("CWsScreenDevice in symbiolinkd (JPEG via ICL)"));
    iW.Key(_L8("formats")); iW.BeginArr(); iW.Str8(_L8("rgb565z")); iW.Str8(_L8("jpeg")); iW.EndArr();
    iW.EndObj();
    iW.Key(_L8("input")); iW.BeginObj();
    TBool sw = HasCap(ECapabilitySwEvent);
    iW.KStr8(_L8("state"), sw ? _L8("ok") : _L8("blocked"));
    iW.KStr8(_L8("detail"), sw ? _L8("SimulateRawEvent in symbiolinkd")
                               : _L8("process lacks SwEvent (reinstall the SIS on an Open4All phone)"));
    iW.Key(_L8("keys")); iW.BeginArr();
    for (TInt i = 0; i < KKeyCount; i++) iW.Str8(TPtrC8((const TUint8*)KKeys[i].iName));
    iW.EndArr();
    iW.KBool(_L8("text"), sw);
    TInt pen = 0;
    if (HAL::Get(HALData::EPen, pen) != KErrNone) pen = 0;
    iW.KBool(_L8("touch"), sw && pen != 0);
    iW.EndObj();
    CapState(iW, _L8("apps"), _L8("ok"), _L8("RApaLsSession GetAllApps/StartApp"));
    CapState(iW, _L8("processes"), _L8("ok"), _L8("TFindProcess"));
    CapNeed(iW, _L8("kill"), ECapabilityPowerMgmt, _L8("PowerMgmt"), _L8("RProcess::Kill (PowerMgmt)"));
    CapNeed(iW, _L8("install"), ECapabilityTrustedUI, _L8("TrustedUI"),
            _L8("SwiUI::RSWInstSilentLauncher (TrustedUI)"));
    CapState(iW, _L8("reboot"), _L8("unsupported"), KRebootReason);
    CapState(iW, _L8("logs"), _L8("ok"), _L8("log.read / log.list"));
    TBool bootOff = FileExists(KBootOffFlag);
    iW.Key(_L8("bootstart")); iW.BeginObj();
    iW.KStr8(_L8("state"), _L8("ok"));
    iW.KBool(_L8("enabled"), !bootOff);
    iW.KStr8(_L8("detail"), bootOff ? _L8("off (C:\\Data\\symbiolink_boot_off.txt exists)")
                                    : _L8("symbiolinkd starts at boot (startup list [e7a3d601].rsc); needs install to C:"));
    iW.EndObj();
    CapState(iW, _L8("fs"), _L8("ok"), HasCap(ECapabilityAllFiles) ? _L8("RFs (AllFiles)") : _L8("RFs"));
    CapState(iW, _L8("battery"), _L8("unsupported"), _L8("in the SymbioLink app only (symdb daemon app)"));
    CapState(iW, _L8("clipboard"), _L8("ok"), _L8("CClipboard plain text (clip.get / clip.set)"));
    CapState(iW, _L8("transport"), _L8("ok"), iSrv.ConnUp() ? _L8("TCP over Wi-Fi (saved access point)")
                                                           : _L8("TCP (Wi-Fi not up: no saved access point or out of range)"));
    CapState(iW, _L8("usb"), _L8("ok"), _L8("symbiolink_usb.exe relay to 127.0.0.1"));
    iSrv.Auth().LoadKeys();
    iW.Key(_L8("auth")); iW.BeginObj();
    iW.KStr8(_L8("state"), _L8("ok"));
    iW.KStr8(_L8("detail"), _L8("HMAC-MD5 challenge for paired PCs; pairing itself needs the app"));
    iW.KInt(_L8("paired"), iSrv.Auth().KeyCount());
    iW.EndObj();
    iW.Key(_L8("daemon")); iW.BeginObj();
    iW.KStr8(_L8("state"), _L8("ok"));
    iW.KStr8(_L8("detail"), _L8("symbiolinkd background server: core ops only; app.py starts the full app"));
    iW.Key(_L8("ops")); iW.BeginArr();
    static const char* const kOps[] = {
        "hello", "auth", "caps", "info", "pair.list", "fs.list", "fs.read", "fs.write",
        "fs.write.end", "fs.mkdir", "fs.rm", "screen.capture", "screen.frame",
        "screen.stream", "screen.stream.stop", "screen.stream.key", "input.key",
        "input.text", "input.touch", "input.tap", "input.swipe", "pkg.install", "pkg.uninstall", "app.list", "app.start",
        "proc.list", "proc.kill", "log.read", "log.list", "sys.reboot",
        "sys.bootstart", "clip.get", "clip.set", "app.py" };
    for (TUint i = 0; i < sizeof(kOps) / sizeof(kOps[0]); i++)
        iW.Str8(TPtrC8((const TUint8*)kOps[i]));
    iW.EndArr();
    iW.EndObj();
    iW.EndObj();
}

// --------------------------------------------------------------------- fs
static void DirPath(const TDesC& aIn, TFileName& aOut)
{
    aOut.Copy(aIn.Left(KMaxFileName - 2));
    if (aOut.Length() == 0) aOut.Copy(_L("C:\\"));
    if (aOut[aOut.Length() - 1] != '\\') aOut.Append('\\');
}

void CConn::OpFsList(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"), _L("C:\\"));
    TFileName dir;
    DirPath(path, dir);
    iW.Reset();
    iW.BeginObj();
    iW.KStr(_L8("path"), path.Length() ? path : TPtrC(_L("C:\\")));
    CDir* entries = NULL;
    TInt e = gFs->GetDir(dir, KEntryAttMaskSupported, ESortByName, entries);
    iW.Key(_L8("entries"));
    iW.BeginArr();
    TBool truncated = EFalse;
    if (e == KErrNone && entries) {
        for (TInt i = 0; i < entries->Count(); i++) {
            if (iW.Length() > 60000) { truncated = ETrue; break; }
            const TEntry& en = (*entries)[i];
            iW.BeginObj();
            iW.KStr(_L8("name"), en.iName);
            iW.KBool(_L8("dir"), en.IsDir());
            iW.KInt(_L8("size"), en.IsDir() ? 0 : en.iSize);
            iW.EndObj();
        }
    }
    delete entries;
    iW.EndArr();
    if (truncated) iW.KBool(_L8("truncated"), ETrue);
    if (e != KErrNone) {
        TBuf8<48> t;
        ErrText(e, t);
        iW.KStr8(_L8("error"), t);
    }
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpFsRead(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("fs.read needs a path")); return; }
    if (iRdOpen) { Err(aSeq, _L8("another read is in progress")); return; }
    TInt e = iRd.Open(*gFs, path, EFileRead | EFileShareReadersOrWriters);
    if (e != KErrNone) {
        TBuf8<48> t; ErrText(e, t);
        ErrFmt(aSeq, _L8("cannot open the file: %S"), &t);
        return;
    }
    TInt size = 0;
    iRd.Size(size);
    iRdOpen = ETrue;
    iRdLeft = size;
    iRdSeq = aSeq;
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.KInt(_L8("size"), size);
    iW.KStr(_L8("path"), path);
    iW.EndObj();
    SendJson(1, aSeq, iW);
    // DATA follows in Drained(), one chunk per empty send queue
}

void CConn::PumpRead()
{
    if (!iRdOpen || iDead) return;
    if (iRdLeft <= 0) { iRd.Close(); iRdOpen = EFalse; return; }
    HBufC8* buf = HBufC8::New(Min(KReadChunk, iRdLeft));
    if (!buf) { Close(_L8("no memory for fs.read")); return; }
    TPtr8 p = buf->Des();
    TInt e = iRd.Read(p, Min(KReadChunk, iRdLeft));
    if (e != KErrNone || p.Length() == 0) {
        // the size was announced: the client would wait forever, so end it
        delete buf;
        iRd.Close();
        iRdOpen = EFalse;
        Close(_L8("fs.read failed mid-file"));
        return;
    }
    iRdLeft -= p.Length();
    SendFrame(2, iRdSeq, p);
    delete buf;
    if (iRdLeft <= 0) { iRd.Close(); iRdOpen = EFalse; }
}

void CConn::OpFsWrite(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("fs.write needs a path")); return; }
    if (iUpOpen) { Err(aSeq, _L8("another upload is in progress")); return; }
    TInt e = iUp.Replace(*gFs, path, EFileWrite | EFileShareExclusive);
    if (e == KErrPathNotFound) {
        gFs->MkDirAll(path);
        e = iUp.Replace(*gFs, path, EFileWrite | EFileShareExclusive);
    }
    if (e != KErrNone) {
        TBuf8<48> t; ErrText(e, t);
        ErrFmt(aSeq, _L8("cannot write the file: %S"), &t);
        return;
    }
    iUpOpen = ETrue;
    iUpGot = 0;
    iUpWant = aArgs.Int(_L8("size"), 0);
    iUpPath.Copy(path.Left(KMaxFileName));
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpFsWriteEnd(TUint aSeq, const CJson& aArgs)
{
    if (!iUpOpen) { Err(aSeq, _L8("no upload in progress")); return; }
    iUp.Close();
    iUpOpen = EFalse;
    TInt want = aArgs.Int(_L8("size"), iUpWant);
    if (want && iUpGot != want) { ErrFmt(aSeq, _L8("size mismatch: got %d want %d"), iUpGot, want); return; }
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue); iW.KInt(_L8("size"), iUpGot); iW.KStr(_L8("path"), iUpPath);
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpFsMkdir(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("fs.mkdir needs a path")); return; }
    TFileName dir;
    DirPath(path, dir);
    TInt e = gFs->MkDirAll(dir);
    if (e != KErrNone && e != KErrAlreadyExists) {
        TBuf8<48> t; ErrText(e, t);
        ErrFmt(aSeq, _L8("mkdir failed: %S"), &t);
        return;
    }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KStr(_L8("path"), path); iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpFsRm(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("fs.rm needs a path")); return; }
    TEntry en;
    TFileName p(path.Left(KMaxFileName));
    if (p.Length() > 3 && p[p.Length() - 1] == '\\') p.SetLength(p.Length() - 1);
    TInt e = gFs->Entry(p, en);
    if (e == KErrNone && en.IsDir()) {
        TFileName dir;
        DirPath(p, dir);
        CDir* entries = NULL;
        e = gFs->GetDir(dir, KEntryAttMaskSupported, ESortNone, entries);
        if (e == KErrNone && entries) {
            for (TInt i = 0; i < entries->Count() && e == KErrNone; i++) {
                TFileName f(dir);
                f.Append((*entries)[i].iName);
                e = gFs->Delete(f);     // like the app: files one level deep
            }
        }
        delete entries;
        if (e == KErrNone) e = gFs->RmDir(dir);
    } else if (e == KErrNone) {
        e = gFs->Delete(p);
    }
    if (e != KErrNone) {
        TBuf8<48> t; ErrText(e, t);
        ErrFmt(aSeq, _L8("rm failed: %S"), &t);
        return;
    }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KStr(_L8("path"), path); iW.EndObj();
    SendJson(1, aSeq, iW);
}

// ----------------------------------------------------------------- screen
static TInt Quality(const CJson& aArgs)
{
    TInt q = aArgs.Int(_L8("quality"), 50);
    if (q <= 0) q = 50;
    if (q < 10) q = 10;
    if (q > 95) q = 95;
    return q;
}

void CConn::OpScreenFrame(TUint aSeq, const CJson& aArgs, TBool aCapture)
{
    if (iJpeg->Busy()) { Err(aSeq, _L8("the JPEG encoder is busy (a stream is running)")); return; }
    CFbsBitmap* bmp = NULL;
    TInt e = iSrv.Screen().Grab(bmp);
    if (e != KErrNone) { ErrFmt(aSeq, _L8("capture failed rc=%d"), e); return; }
    TSize s = bmp->SizeInPixels();
    iJpegW = s.iWidth; iJpegH = s.iHeight;
    TInt q = aCapture ? 75 : Quality(aArgs);
    e = iJpeg->Start(bmp, q, aCapture ? 0 : KMaxPayload);
    if (e != KErrNone) { ErrFmt(aSeq, _L8("JPEG encoder failed rc=%d"), e); return; }
    iJpegFor = aCapture ? EJpegCapture : EJpegFrame;
    iJpegSeq = aSeq;
}

void CConn::JpegDone(TInt aErr, HBufC8* aData, TInt aQuality)
{
    TJpegFor what = iJpegFor;
    iJpegFor = EJpegNone;
    if (iDead) { delete aData; return; }
    if (what == EJpegStream) {
        iStBusy = EFalse;
        if (!iStreaming) { delete aData; return; }
        if (aErr != KErrNone) { delete aData; StreamEnd(ETrue, aErr); return; }
        SendFrame(2, iStSeq, *aData);
        delete aData;
        iStFrames++;
        iStKey = EFalse;
        if (iStMax > 0 && iStFrames >= iStMax) StreamEnd(EFalse, 0);
        return;
    }
    if (what != EJpegFrame && what != EJpegCapture) { delete aData; return; }
    if (aErr != KErrNone) {
        ErrFmt(iJpegSeq, aErr == KErrTooBig ? _L8("frame too large even at quality 10")
                                            : _L8("JPEG encode failed rc=%d"), aErr);
        return;
    }
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.KStr8(_L8("mime"), _L8("image/jpeg"));
    iW.KInt(_L8("width"), iJpegW);
    iW.KInt(_L8("height"), iJpegH);
    iW.KInt(_L8("size"), aData->Length());
    if (what == EJpegFrame) iW.KInt(_L8("quality"), aQuality);
    iW.KStr8(_L8("source"), _L8("native"));
    iW.EndObj();
    SendJson(1, iJpegSeq, iW);
    SendData(iJpegSeq, *aData);
    delete aData;
}

void CConn::OpStream(TUint aSeq, const CJson& aArgs)
{
    if (iStreaming) { Err(aSeq, _L8("a stream is already running")); return; }
    TPtrC fmt = aArgs.Str(_L8("format"), _L("jpeg"));
    iStRgb = fmt == _L("rgb565z");
    iStQuality = Quality(aArgs);
    iStInterval = aArgs.Int(_L8("interval_ms"), 0);
    if (iStInterval < 0) iStInterval = 0;
    iStMax = aArgs.Int(_L8("max_frames"), 0);
    if (iStMax < 0) iStMax = 0;
    iStSeq = aSeq;
    iStFrames = 0;
    iStKey = ETrue;
    iStBusy = EFalse;
    iStIdleUs = 30000;
    iStLast.UniversalTime();
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.KStr8(_L8("mime"), iStRgb ? _L8("application/x-symbiolink-rgb565z") : _L8("image/jpeg"));
    iW.KStr8(_L8("format"), iStRgb ? _L8("rgb565z") : _L8("jpeg"));
    iW.KInt(_L8("quality"), iStQuality);
    iW.KInt(_L8("interval_ms"), iStInterval);
    iW.KInt(_L8("max_frames"), iStMax);
    iW.KStr8(_L8("source"), _L8("native"));
    iW.EndObj();
    SendJson(1, aSeq, iW);
    iStreaming = ETrue;
    TPtrC8 fmt8(iStRgb ? _L8("rgb565z") : _L8("jpeg"));
    Log(_L8("stream start (%S, q %d)"), &fmt8, iStQuality);
    // the first update goes out from Drained() once the reply is written
}

void CConn::OpStreamStop(TUint aSeq)
{
    TInt n = iStFrames;
    if (iStreaming) {
        iStreaming = EFalse;
        iTimer->Cancel();
        iSrv.Screen().DeltaFree();
        Log(_L8("stream stop after %d updates"), n);
    }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KInt(_L8("frames"), n); iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::StreamEnd(TBool aErr, TInt aCode)
{
    if (!iStreaming) return;
    iStreaming = EFalse;
    iTimer->Cancel();
    iSrv.Screen().DeltaFree();
    if (aErr) {
        ErrFmt(iStSeq, _L8("capture failed rc=%d"), aCode);
        return;
    }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KBool(_L8("end"), ETrue);
    iW.KInt(_L8("frames"), iStFrames); iW.EndObj();
    SendJson(1, iStSeq, iW);
}

void CConn::StreamStep()
{
    if (!iStreaming || iDead || iStBusy || !iSender->Idle()) return;
    if (iTimer->IsActive()) return;
    TTime now;
    now.UniversalTime();
    if (iStInterval > 0 && iStFrames > 0) {
        TInt64 gone = now.MicroSecondsFrom(iStLast).Int64();
        TInt64 want = (TInt64)iStInterval * 1000;
        if (gone < want) {
            iTimer->After(TTimeIntervalMicroSeconds32((TInt)(want - gone)));
            return;
        }
    }
    iStLast = now;
    if (iStRgb) {
        RPointerArray<HBufC8> pieces;
        TInt e = iSrv.Screen().Delta(iStKey, 1, pieces);
        if (e != KErrNone) { pieces.ResetAndDestroy(); StreamEnd(ETrue, e); return; }
        if (pieces.Count() == 0) {
            pieces.Close();
            iTimer->After(iStIdleUs);
            if (iStIdleUs < 120000) iStIdleUs += 15000;
            return;
        }
        iStIdleUs = 30000;
        iStKey = EFalse;
        for (TInt i = 0; i < pieces.Count(); i++) SendFrame(2, iStSeq, *pieces[i]);
        pieces.ResetAndDestroy();
        iStFrames++;
        if (iStMax > 0 && iStFrames >= iStMax) StreamEnd(EFalse, 0);
        return;
    }
    CFbsBitmap* bmp = NULL;
    TInt e = iSrv.Screen().Grab(bmp);
    if (e == KErrNone) e = iJpeg->Start(bmp, iStQuality, KMaxPayload);
    if (e != KErrNone) { StreamEnd(ETrue, e); return; }
    iJpegFor = EJpegStream;
    iStBusy = ETrue;
}

void CConn::Drained()
{
    if (iDead) return;
    if (iAfter == EAfterSelfUpdate) {
        iAfter = EAfterNone;
        TBuf<KMaxFileName + 20> args;
        args.Copy(iAfterPath.Left(KMaxFileName));
        args.Append(' ');
        args.Append((TChar)iAfterDrive);
        args.Append(_L(" e7a3d601"));
        TInt e = StartExe(KUpdaterExe, args);
        if (e == KErrNone) {
            Log(_L8("self update: updater started, exiting"));
            iSrv.Quit(_L8("self update"));
        } else {
            Log(_L8("self update: updater not started (%d)"), e);
        }
        return;
    }
    if (iRdOpen) { PumpRead(); return; }
    if (iStreaming) StreamStep();
}

// ------------------------------------------------------------------ input
void CConn::OpKey(TUint aSeq, const CJson& aArgs)
{
    TBuf8<16> name;
    name.Copy(aArgs.Str(_L8("key")).Left(16));
    name.LowerCase();
    TInt k = -1;
    for (TInt i = 0; i < KKeyCount; i++)
        if (name == TPtrC8((const TUint8*)KKeys[i].iName)) k = i;
    if (k < 0) {
        TBuf8<240> known;
        for (TInt i = 0; i < KKeyCount; i++) {
            if (i) known.Append(_L8(", "));
            known.Append(TPtrC8((const TUint8*)KKeys[i].iName));
        }
        ErrFmt(aSeq, _L8("unknown key '%S' (known: %S)"), &name, &known);
        return;
    }
    TBuf8<8> act;
    act.Copy(aArgs.Str(_L8("action"), _L("press")).Left(8));
    TInt action = act == _L8("press") ? 0 : act == _L8("down") ? 1 : act == _L8("up") ? 2 : -1;
    if (action < 0) { ErrFmt(aSeq, _L8("unknown action '%S' (press, down, up)"), &act); return; }
    if (!HasCap(ECapabilitySwEvent)) {
        Err(aSeq, _L8("process lacks SwEvent (reinstall the SIS on an Open4All phone)"));
        return;
    }
    // no End-key detour: the daemon has no window, End never closes it
    iSrv.Screen().InjectKey(KKeys[k].iScan, action);
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue); iW.KStr8(_L8("key"), name); iW.KStr8(_L8("action"), act);
    iW.KInt(_L8("scan"), KKeys[k].iScan); iW.KInt(_L8("code"), KKeys[k].iCode);
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

// input.touch {action, x, y} / input.tap {x, y} / input.swipe {x1, y1, x2,
// y2, duration_ms} - same ops and limits as phone/server/handlers.py.
void CConn::OpTouch(TUint aSeq, const TDesC8& aOp, const CJson& aArgs)
{
    if (!HasCap(ECapabilitySwEvent)) {
        Err(aSeq, _L8("process lacks SwEvent (reinstall the SIS on an Open4All phone)"));
        return;
    }
    TInt pen = 0;
    if (HAL::Get(HALData::EPen, pen) != KErrNone || !pen) {
        Err(aSeq, _L8("touch input unsupported: no touch screen (HAL EPen = 0)"));
        return;
    }
    CSlScreen& scr = iSrv.Screen();
    TInt e = KErrNone;
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue);
    if (aOp == _L8("input.touch")) {
        TBuf8<8> act;
        act.Copy(aArgs.Str(_L8("action")).Left(8));
        TInt a = act == _L8("down") ? 0 : act == _L8("move") ? 1 : act == _L8("up") ? 2 : -1;
        if (a < 0) { ErrFmt(aSeq, _L8("unknown touch action '%S' (down, move, up)"), &act); return; }
        TInt x = aArgs.Int(_L8("x"), -1), y = aArgs.Int(_L8("y"), -1);
        e = scr.InjectPointer(x, y, a);
        iW.KStr8(_L8("action"), act); iW.KInt(_L8("x"), x); iW.KInt(_L8("y"), y);
    } else if (aOp == _L8("input.tap")) {
        TInt x = aArgs.Int(_L8("x"), -1), y = aArgs.Int(_L8("y"), -1);
        e = scr.InjectPointer(x, y, 0);
        if (e == KErrNone) e = scr.InjectPointer(x, y, 2);
        iW.KInt(_L8("x"), x); iW.KInt(_L8("y"), y);
    } else {
        TInt x1 = aArgs.Int(_L8("x1"), -1), y1 = aArgs.Int(_L8("y1"), -1);
        TInt x2 = aArgs.Int(_L8("x2"), -1), y2 = aArgs.Int(_L8("y2"), -1);
        TInt ms = aArgs.Int(_L8("duration_ms"), 300);
        if (ms < 0) ms = 0;
        if (ms > 5000) ms = 5000;
        TInt steps = ms / 20;
        if (steps < 1) steps = 1;
        e = scr.InjectPointer(x1, y1, 0);
        for (TInt i = 1; e == KErrNone && i <= steps; i++) {
            User::After(ms * 1000 / steps);
            if (x1 != x2 || y1 != y2)
                e = scr.InjectPointer(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, 1);
        }
        TInt e2 = scr.InjectPointer(x2, y2, 2);
        if (e == KErrNone) e = e2;
        iW.KInt(_L8("x1"), x1); iW.KInt(_L8("y1"), y1);
        iW.KInt(_L8("x2"), x2); iW.KInt(_L8("y2"), y2); iW.KInt(_L8("duration_ms"), ms);
    }
    if (e != KErrNone) {
        ErrFmt(aSeq, _L8("%S failed rc=%d (x, y must be inside the screen)"), &aOp, e);
        return;
    }
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpText(TUint aSeq, const CJson& aArgs)
{
    TPtrC text = aArgs.Str(_L8("text"));
    if (text.Length() > 256) { Err(aSeq, _L8("text too long (max 256 characters)")); return; }
    if (!HasCap(ECapabilitySwEvent)) {
        Err(aSeq, _L8("process lacks SwEvent (reinstall the SIS on an Open4All phone)"));
        return;
    }
    for (TInt i = 0; i < text.Length(); i++) iSrv.Screen().SendChar(text[i]);
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KInt(_L8("sent"), text.Length()); iW.EndObj();
    SendJson(1, aSeq, iW);
}

// --------------------------------------------------------------- packages
void CConn::OpInstall(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("pkg.install needs a path")); return; }
    if (!FileExists(path)) { TBuf8<256> p8; p8.Copy(path.Left(200)); ErrFmt(aSeq, _L8("no such file: %S"), &p8); return; }
    TBuf<4> d(aArgs.Str(_L8("drive"), _L("C")).Left(1));
    d.UpperCase();
    if (d.Length() == 0) d.Copy(_L("C"));
    if (!(d[0] == 'C' || d[0] == 'E')) { Err(aSeq, _L8("drive must be C or E")); return; }
    TBool overwrite = !aArgs.Has(_L8("overwrite")) || aArgs.Bool(_L8("overwrite"));
    TUint uid = 0;
    TBool haveUid = SisUid(path, uid) == KErrNone;
    if (!haveUid && aArgs.Str(_L8("uid")).Length())
        haveUid = ParseUid(aArgs.Str(_L8("uid")), uid) == KErrNone;
    TBuf8<12> uidHex;
    if (haveUid) HexUid(uidHex, uid);
    iW.Reset();
    iW.BeginObj();
    iW.KStr(_L8("path"), path);
    iW.KStr(_L8("drive"), d);
    iW.Key(_L8("uid")); if (haveUid) iW.Str8(uidHex); else iW.Null();
    if (haveUid && uid == KAppUid) {
        // SymbioLink's own package holds this exe: the updater does it
        // after this reply is out, and the daemon exits for it.
        TBuf8<80> detail;
        detail.Format(_L8("handing over to the updater, reconnect in ~%d s"), KSelfRestartS);
        iW.KBool(_L8("ok"), ETrue);
        iW.KBool(_L8("self"), ETrue);
        iW.KStr8(_L8("detail"), detail);
        iW.KStr8(_L8("message"), detail);
        iW.KInt(_L8("reconnect_after"), KSelfRestartS);
        iW.EndObj();
        iAfter = EAfterSelfUpdate;
        iAfterPath.Copy(path.Left(KMaxFileName));
        iAfterDrive = d[0];
        SendJson(1, aSeq, iW);
        return;
    }
    Log(_L8("pkg.install 0x%08x to %c:"), uid, (TUint)d[0]);
    TInt rc = KErrGeneral;
    TRAPD(trapped, rc = SwiSilentInstall(path, TChar(d[0]), overwrite));
    if (trapped != KErrNone) rc = trapped;
    Log(_L8("pkg.install -> %d"), rc);
    TBuf8<100> t;
    ErrText(rc, t);
    iW.KBool(_L8("ok"), rc == KErrNone);
    iW.KInt(_L8("code"), rc);
    iW.KStr8(_L8("result"), t);
    iW.EndObj();
    SendJson(1, aSeq, iW);
    iSrv.StartRelay();        // in case the installer stopped it
}

void CConn::OpUninstall(TUint aSeq, const CJson& aArgs)
{
    TUint uid = 0;
    if (ParseUid(aArgs.Str(_L8("uid")), uid) != KErrNone || uid == 0) {
        TBuf8<40> u; u.Copy(aArgs.Str(_L8("uid")).Left(40));
        ErrFmt(aSeq, _L8("bad uid '%S'"), &u);
        return;
    }
    if (uid == KAppUid && !aArgs.Bool(_L8("force"))) {
        Err(aSeq, _L8("refusing to uninstall SymbioLink itself (pass force to do it anyway)"));
        return;
    }
    TInt rc = KErrGeneral;
    TRAPD(trapped, rc = SwiSilentUninstall(uid));
    if (trapped != KErrNone) rc = trapped;
    TBuf8<12> hex; HexUid(hex, uid);
    TBuf8<100> t; ErrText(rc, t);
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), rc == KErrNone); iW.KStr8(_L8("uid"), hex);
    iW.KInt(_L8("code"), rc); iW.KStr8(_L8("result"), t);
    iW.EndObj();
    SendJson(1, aSeq, iW);
    iSrv.StartRelay();
}

// ------------------------------------------------------------------- apps
void CConn::OpAppList(TUint aSeq)
{
    RApaLsSession ls;
    TInt e = ls.Connect();
    if (e != KErrNone) { ErrFmt(aSeq, _L8("RApaLsSession failed rc=%d"), e); return; }
    TApaAppInfo* info = new TApaAppInfo;
    if (!info) { ls.Close(); Err(aSeq, _L8("no memory")); return; }
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.Key(_L8("apps"));
    iW.BeginArr();
    e = ls.GetAllApps();
    TInt tries = 0;
    while (e == KErrNone) {
        TInt r = ls.GetNextApp(*info);
        if (r == RApaLsSession::EAppListInvalid && tries < 20) {
            tries++;
            User::After(250000);
            ls.GetAllApps();
            continue;
        }
        if (r != KErrNone) break;
        TBuf8<12> hex; HexUid(hex, (TUint)info->iUid.iUid);
        iW.BeginObj();
        iW.KStr8(_L8("uid"), hex);
        iW.KStr(_L8("caption"), info->iCaption);
        iW.KStr(_L8("exe"), info->iFullName);
        iW.EndObj();
    }
    delete info;
    ls.Close();
    iW.EndArr();
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

// uid from args uid, or exact caption, or a unique caption substring
TInt CConn::FindApp(const CJson& aArgs, TUint& aUid, TDes8& aWhy)
{
    if (aArgs.Str(_L8("uid")).Length()) {
        if (ParseUid(aArgs.Str(_L8("uid")), aUid) != KErrNone) { aWhy.Copy(_L8("bad uid")); return KErrArgument; }
        return KErrNone;
    }
    TBuf<64> name(aArgs.Str(_L8("name")).Left(64));
    name.LowerCase();
    if (name.Length() == 0) { aWhy.Copy(_L8("app.start needs uid or name")); return KErrArgument; }
    RApaLsSession ls;
    TInt e = ls.Connect();
    if (e != KErrNone) { aWhy.Format(_L8("RApaLsSession failed rc=%d"), e); return e; }
    TApaAppInfo* info = new TApaAppInfo;
    if (!info) { ls.Close(); aWhy.Copy(_L8("no memory")); return KErrNoMemory; }
    TInt hits = 0;
    TBool exact = EFalse;
    TUint hit = 0;
    e = ls.GetAllApps();
    while (e == KErrNone && !exact) {
        if (ls.GetNextApp(*info) != KErrNone) break;
        TBuf<KApaMaxAppCaption> cap(info->iCaption);
        cap.LowerCase();
        if (cap == name) { exact = ETrue; hit = (TUint)info->iUid.iUid; break; }
        if (cap.Find(name) >= 0) { hits++; hit = (TUint)info->iUid.iUid; }
    }
    delete info;
    ls.Close();
    TBuf8<64> n8; n8.Copy(name);
    if (exact || hits == 1) { aUid = hit; return KErrNone; }
    if (hits == 0) { aWhy.Format(_L8("no app called '%S'"), &n8); return KErrNotFound; }
    aWhy.Format(_L8("'%S' matches %d apps, use the uid"), &n8, hits);
    return KErrArgument;
}

void CConn::OpAppStart(TUint aSeq, const CJson& aArgs)
{
    TUint uid = 0;
    TBuf8<120> why;
    if (FindApp(aArgs, uid, why) != KErrNone) { Err(aSeq, why); return; }
    TInt rc = StartAppUid(uid);
    TBuf8<12> hex; HexUid(hex, uid);
    TBuf8<100> t; ErrText(rc, t);
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), rc == KErrNone); iW.KStr8(_L8("uid"), hex);
    iW.KInt(_L8("code"), rc); iW.KStr8(_L8("result"), t);
    if (uid == KAppUid && rc == KErrNone) {
        iW.KInt(_L8("reconnect_after"), KAppStartS);
        iW.KStr8(_L8("detail"), _L8("the SymbioLink app takes over the port; reconnect"));
    }
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpAppPy(TUint aSeq)
{
    TInt rc = iSrv.StartApp(ETrue);
    TBuf8<100> t; ErrText(rc, t);
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), rc == KErrNone);
    iW.KStr8(_L8("uid"), _L8("e7a3d601"));
    iW.KInt(_L8("code"), rc); iW.KStr8(_L8("result"), t);
    iW.KInt(_L8("reconnect_after"), KAppStartS);
    iW.KStr8(_L8("detail"), _L8("starting the SymbioLink app (PyS60); symbiolinkd hands the port "
                                "over to it as soon as it runs: reconnect"));
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

// -------------------------------------------------------------- processes
void CConn::OpProcList(TUint aSeq)
{
    iW.Reset();
    iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue);
    iW.Key(_L8("procs"));
    iW.BeginArr();
    TProcessId self = RProcess().Id();
    TFindProcess find(_L("*"));
    TFullName name;
    while (find.Next(name) == KErrNone) {
        RProcess p;
        TUint sid = 0;
        TInt prio = 0, exitType = -1;
        TBool isSelf = EFalse;
        if (p.Open(find) == KErrNone) {
            sid = (TUint)p.SecureId().iId;
            prio = (TInt)p.Priority();
            exitType = (TInt)p.ExitType();
            isSelf = p.Id() == self;
            p.Close();
        }
        TBuf8<12> hex; HexUid(hex, sid);
        iW.BeginObj();
        iW.KStr(_L8("name"), name);
        iW.KStr8(_L8("sid"), hex);
        iW.KInt(_L8("priority"), prio);
        const TDesC8& et = exitType == EExitKill ? _L8("kill") : exitType == EExitTerminate ? _L8("terminate")
                         : exitType == EExitPanic ? _L8("panic") : exitType == EExitPending ? _L8("running")
                         : _L8("unknown");
        iW.KStr8(_L8("exit_type"), et);
        iW.KBool(_L8("running"), exitType == EExitPending);
        iW.KBool(_L8("self"), isSelf);
        iW.EndObj();
    }
    iW.EndArr();
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpProcKill(TUint aSeq, const CJson& aArgs)
{
    TBool force = aArgs.Bool(_L8("force"));
    TUint wantUid = 0;
    TBool byUid = EFalse;
    if (aArgs.Str(_L8("uid")).Length()) {
        if (ParseUid(aArgs.Str(_L8("uid")), wantUid) != KErrNone) { Err(aSeq, _L8("bad uid")); return; }
        byUid = ETrue;
    }
    TBuf<64> name(aArgs.Str(_L8("name")).Left(64));
    name.LowerCase();
    if (!byUid && name.Length() == 0) { Err(aSeq, _L8("proc.kill needs uid or name")); return; }
    if (name.Length() > 4 && name.Right(4) == _L(".exe")) name.SetLength(name.Length() - 4);
    // names/uids from the app list: exe base name or caption
    RArray<TUint> uids;
    RPointerArray<HBufC> names;
    if (!byUid) {
        HBufC* n = name.Alloc();
        if (n && names.Append(n) != KErrNone) delete n;
        RApaLsSession ls;
        if (ls.Connect() == KErrNone) {
            TApaAppInfo* info = new TApaAppInfo;
            if (info && ls.GetAllApps() == KErrNone) {
                while (ls.GetNextApp(*info) == KErrNone) {
                    TParsePtrC pp(info->iFullName);
                    TBuf<64> base;
                    ProcBase(pp.NameAndExt(), base);
                    TBuf<KApaMaxAppCaption> cap(info->iCaption);
                    cap.LowerCase();
                    if (base == name || cap == name) {
                        HBufC* b = base.Alloc();
                        if (b && names.Append(b) != KErrNone) delete b;
                        uids.Append((TUint)info->iUid.iUid);
                    }
                }
            }
            delete info;
            ls.Close();
        }
    }
    TProcessId self = RProcess().Id();
    TFindProcess find(_L("*"));
    TFullName full;
    RPointerArray<HBufC> targets;
    TBuf8<200> refuse;
    while (find.Next(full) == KErrNone && refuse.Length() == 0) {
        RProcess p;
        if (p.Open(find) != KErrNone) continue;
        TBool running = p.ExitType() == EExitPending;
        TUint sid = (TUint)p.SecureId().iId;
        TBool isSelf = p.Id() == self;
        p.Close();
        if (!running) continue;
        TBuf<64> base;
        ProcBase(full, base);
        TBool hit;
        if (byUid) {
            hit = sid == wantUid;
        } else {
            TBuf<KMaxFullName> lower(full);
            lower.LowerCase();
            hit = lower == name || uids.Find(sid) >= 0;
            for (TInt i = 0; !hit && i < names.Count(); i++) hit = *names[i] == base;
        }
        if (!hit) continue;
        if (isSelf || sid == KSelfSid) { refuse.Copy(_L8("refusing to kill the SymbioLink server itself")); break; }
        TBool core = EFalse;
        for (TUint i = 0; i < sizeof(KCoreProcs) / sizeof(KCoreProcs[0]); i++) {
            TBuf<32> c; c.Copy(TPtrC8((const TUint8*)KCoreProcs[i]));
            if (base == c) core = ETrue;
        }
        if (core && !force) {
            TBuf8<KMaxFullName> f8; f8.Copy(full.Left(100));
            refuse.Format(_L8("%S is a core system process (use force)"), &f8);
            break;
        }
        HBufC* t = full.Alloc();
        if (t && targets.Append(t) != KErrNone) delete t;
    }
    names.ResetAndDestroy();
    uids.Close();
    if (refuse.Length()) { targets.ResetAndDestroy(); Err(aSeq, refuse); return; }
    if (targets.Count() == 0) { Err(aSeq, _L8("no running process matches")); return; }
    if (!HasCap(ECapabilityPowerMgmt)) {
        targets.ResetAndDestroy();
        Err(aSeq, _L8("process lacks PowerMgmt (reinstall the SIS on an Open4All phone)"));
        return;
    }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.Key(_L8("killed")); iW.BeginArr();
    TInt failed = KErrNone;
    for (TInt i = 0; i < targets.Count(); i++) {
        RProcess p;
        TInt e = p.Open(*targets[i]);
        if (e == KErrNone) {
            if (p.ExitType() == EExitPending) p.Kill(KErrNone);
            p.Close();
            iW.Str(*targets[i]);
        } else {
            failed = e;
        }
    }
    iW.EndArr(); iW.EndObj();
    targets.ResetAndDestroy();
    if (failed != KErrNone) {
        TBuf8<48> t; ErrText(failed, t);
        ErrFmt(aSeq, _L8("kill failed: %S"), &t);
        return;
    }
    SendJson(1, aSeq, iW);
}

// ------------------------------------------------------------------- logs
void CConn::OpLogRead(TUint aSeq, const CJson& aArgs)
{
    TPtrC path = aArgs.Str(_L8("path"));
    if (path.Length() == 0) { Err(aSeq, _L8("log.read needs a path")); return; }
    TInt offset = aArgs.Int(_L8("offset"), 0);
    TInt limit = aArgs.Int(_L8("max"), KMaxPayload);
    if (limit <= 0 || limit > KMaxPayload) limit = KMaxPayload;
    RFile f;
    TInt e = f.Open(*gFs, path, EFileRead | EFileShareReadersOrWriters);
    if (e != KErrNone) {
        TBuf8<256> p8; p8.Copy(path.Left(200));
        ErrFmt(aSeq, _L8("no such file: %S"), &p8);
        return;
    }
    TInt total = 0;
    f.Size(total);
    if (offset < 0) { offset = total + offset; if (offset < 0) offset = 0; }
    if (offset > total) offset = 0;      // truncated or recreated: start over
    HBufC8* data = HBufC8::New(Min(limit, Max(1, total - offset)));
    if (!data) { f.Close(); Err(aSeq, _L8("no memory")); return; }
    TPtr8 dp = data->Des();
    if (offset < total) {
        e = f.Read(offset, dp, Min(limit, total - offset));
        if (e != KErrNone) dp.Zero();
    }
    f.Close();
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue); iW.KStr(_L8("path"), path);
    iW.KInt(_L8("offset"), offset + dp.Length()); iW.KInt(_L8("start"), offset);
    iW.KInt(_L8("size"), dp.Length()); iW.KInt(_L8("file_size"), total);
    iW.EndObj();
    SendJson(1, aSeq, iW);
    if (dp.Length() > 0) SendData(aSeq, dp);
    delete data;
}

void CConn::OpLogList(TUint aSeq)
{
    static const TText* const kDirs[] = { _S("E:\\"), _S("C:\\Data\\"), _S("C:\\") };
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.Key(_L8("logs")); iW.BeginArr();
    for (TUint d = 0; d < 3; d++) {
        TPtrC dir(kDirs[d]);
        TFileName pat(dir);
        pat.Append(_L("*_log.txt"));
        CDir* entries = NULL;
        if (gFs->GetDir(pat, KEntryAttNormal, ESortByName, entries) == KErrNone && entries) {
            for (TInt i = 0; i < entries->Count(); i++) {
                TFileName full(dir);
                full.Append((*entries)[i].iName);
                iW.BeginObj();
                iW.KStr(_L8("path"), full);
                iW.KInt(_L8("size"), (*entries)[i].iSize);
                iW.EndObj();
            }
        }
        delete entries;
    }
    iW.EndArr(); iW.EndObj();
    SendJson(1, aSeq, iW);
}

void CConn::OpBootstart(TUint aSeq, const CJson& aArgs)
{
    if (aArgs.Has(_L8("enable"))) {
        if (aArgs.Bool(_L8("enable"))) {
            gFs->Delete(KBootOffFlag);
        } else {
            RFile f;
            if (f.Replace(*gFs, KBootOffFlag, EFileWrite) == KErrNone) {
                f.Write(_L8("SymbioLink: delete this file to start at boot again\n"));
                f.Close();
            }
        }
    }
    TBool off = FileExists(KBootOffFlag);
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue); iW.KBool(_L8("enabled"), !off);
    iW.KStr8(_L8("detail"), off ? _L8("off (C:\\Data\\symbiolink_boot_off.txt exists)")
                                : _L8("symbiolinkd starts at boot (startup list [e7a3d601].rsc); needs install to C:"));
    iW.EndObj();
    SendJson(1, aSeq, iW);
}

// -------------------------------------------------------------- clipboard
void CConn::OpClipGet(TUint aSeq)
{
    HBufC* text = NULL;
    TInt e = ClipGet(text);
    if (e != KErrNone) { ErrFmt(aSeq, _L8("clipboard read failed rc=%d"), e); return; }
    iW.Reset(); iW.BeginObj();
    iW.KBool(_L8("ok"), ETrue); iW.KInt(_L8("length"), text->Length()); iW.KStr(_L8("text"), *text);
    iW.EndObj();
    delete text;
    SendJson(1, aSeq, iW);
}

void CConn::OpClipSet(TUint aSeq, const CJson& aArgs)
{
    if (!aArgs.Has(_L8("text"))) { Err(aSeq, _L8("clip.set needs text")); return; }
    TPtrC text = aArgs.Str(_L8("text"));
    if (text.Length() > 16384) { Err(aSeq, _L8("text too long (max 16384 characters)")); return; }
    TInt e = ClipSet(text);
    if (e != KErrNone) { ErrFmt(aSeq, _L8("clipboard write failed rc=%d"), e); return; }
    iW.Reset(); iW.BeginObj(); iW.KBool(_L8("ok"), ETrue); iW.KInt(_L8("length"), text.Length()); iW.EndObj();
    SendJson(1, aSeq, iW);
}

// ================================================================ CServer
CServer* CServer::NewL()
{
    CServer* self = new (ELeave) CServer;
    CleanupStack::PushL(self);
    self->ConstructL();
    CleanupStack::Pop(self);
    return self;
}

void CServer::ConstructL()
{
    iStartUptime = UptimeS();
    iLastAppStart = -1000;
    User::LeaveIfError(iSs.Connect());
    iAuth = CSlAuth::NewL(*gFs);
    iScreen = CSlScreen::NewL();
    iTick = CPeriodic::NewL(CActive::EPriorityStandard);
    iReaper = new (ELeave) CAsyncCallBack(TCallBack(ReapCb, this), CActive::EPriorityStandard);
    iWifi = new (ELeave) CWifi(*this);
    iPort = ReadIntFile(KPortFile, KDefaultPort);
    if (iPort < 1024 || iPort > 65535 || iPort == KAnnouncePort) iPort = KDefaultPort;
    TInt dev = ReadIntFile(KDevFile, 0);
    if (dev >= 1024 && dev <= 65535 && dev != iPort && dev != KAnnouncePort) {
        iDev = ETrue;
        iPort = dev;
    }
    // model from the firmware string (V xx.x dd-mm-yy RM-348 ...)
    iModel.Copy(_L8("Symbian"));
    if (SysUtil::GetSWVersion(iSw) == KErrNone) {
        for (TInt i = 0; i < iSw.Length(); i++)
            if (iSw[i] < 0x20) iSw[i] = ' ';
        TInt at = iSw.Find(_L("RM-"));
        if (at >= 0) {
            TBuf8<12> rm(_L8("RM-"));
            for (TInt i = at + 3; i < iSw.Length() && rm.Length() < 10 && TChar(iSw[i]).IsDigit(); i++)
                rm.Append((TUint8)iSw[i]);
            if (rm.Length() > 3) {
                iModel.Copy(_L8("Nokia "));
                iModel.Append(rm);
                for (TUint i = 0; i < sizeof(KModels) / sizeof(KModels[0]); i++)
                    if (rm == TPtrC8((const TUint8*)KModels[i].iRm))
                        iModel.Copy(TPtrC8((const TUint8*)KModels[i].iModel));
            }
        }
    }
}

CServer::~CServer()
{
    Cancel();
    delete iTick;
    delete iReaper;
    delete iClient;
    iDeadConns.ResetAndDestroy();
    CloseListener();
    if (iUdpOpen) iUdp.Close();
    delete iWifi;
    if (iConnOpen) iConn.Close();
    delete iScreen;
    delete iAuth;
    iSs.Close();
}

void CServer::StartL()
{
    TBuf8<KSysUtilVersionTextLength> sw8;
    sw8.Copy(iSw.Left(60));
    Log(_L8("%S starting: port %d, uptime %d s, model %S, fw '%S', AllFiles %d SwEvent %d"),
        &KServer, iPort, iStartUptime, &iModel, &sw8,
        HasCap(ECapabilityAllFiles), HasCap(ECapabilitySwEvent));
    Log(_L8("phone id %S, %d paired PC(s)"), &iAuth->PhoneId(), iAuth->KeyCount());
    if (iDev) Log(_L8("DEV MODE (C:\\Data\\symbiolinkd_dev.txt): port %d, no hand-over"), iPort);
    else StartRelay();
    StartWifi();
    if (!iDev && ProcessRunning(KAppPattern, KAppUid)) {
        iYielded = ETrue;
        Log(_L8("the SymbioLink app is running: waiting for it to exit"));
    } else {
        OpenListener();
    }
    // At boot the startup list starts only this exe. The app is started too
    // when C:\Data\symbiolink_boot_app.txt exists (and boot start is on).
    if (!iDev && iStartUptime < KBootWindowS && FileExists(KBootAppFlag) && !FileExists(KBootOffFlag)) {
        Log(_L8("boot: starting the app (symbiolink_boot_app.txt)"));
        StartApp(ETrue);
    }
    iTick->Start(KTickUs, KTickUs, TCallBack(TickCb, this));
}

void CServer::StartRelay()
{
    TBuf<40> tok;
    tok.Copy(iAuth->RelayToken());
    TInt e = StartExe(KRelayExe, tok);
    if (e != KErrNone) Log(_L8("relay start failed %d"), e);
}

TInt CServer::StartApp(TBool aForce)
{
    TInt now = UptimeS();
    if (!aForce && now - iLastAppStart < 30) return KErrNone;   // already on its way
    if (ProcessRunning(KAppPattern, KAppUid)) return KErrNone;
    iLastAppStart = now;
    TInt e = StartAppUid(KAppUid);
    Log(_L8("starting the app -> %d"), e);
    return e;
}

void CServer::Quit(const TDesC8& aWhy)
{
    Log(_L8("exit: %S"), &aWhy);
    CActiveScheduler::Stop();
}

void CServer::StartWifi()
{
    if (iConnUp || iConnStarting) return;
    TInt iap = ReadIntFile(KApFile, -1);
    if (iap <= 0) {
        iWifiNextTry = iTicks + 120;
        return;
    }
    if (!iConnOpen) {
        if (iConn.Open(iSs) != KErrNone) { iWifiNextTry = iTicks + 120; return; }
        iConnOpen = ETrue;
    }
    Log(_L8("wifi: starting access point %d (no prompt)"), iap);
    iConnStarting = ETrue;
    static_cast<CWifi*>(iWifi)->Start(iap);
}

TInt CServer::OpenListener()
{
    if (iListening) return KErrNone;
    TInt e = iListen.Open(iSs, KAfInet, KSockStream, KProtocolInetTcp);
    if (e != KErrNone) { Log(_L8("listen: open %d"), e); return e; }
    iListen.SetOpt(KSoReuseAddr, KSolInetIp, 1);
    TInetAddr addr(KInetAddrAny, iPort);
    e = iListen.Bind(addr);
    if (e == KErrNone) e = iListen.Listen(4);
    if (e != KErrNone) {
        iListen.Close();
        if (iTicks % 20 == 0) Log(_L8("listen on %d failed %d (retrying)"), iPort, e);
        return e;
    }
    iListening = ETrue;
    Log(_L8("listening on %d"), iPort);
    ArmAccept();
    return KErrNone;
}

void CServer::ArmAccept()
{
    if (!iListening || IsActive()) return;
    if (!iBlankOpen) {
        if (iBlank.Open(iSs) != KErrNone) return;
        iBlankOpen = ETrue;
    }
    iListen.Accept(iBlank, iStatus);
    SetActive();
}

void CServer::CloseListener()
{
    if (IsActive()) Cancel();
    if (iBlankOpen) { iBlank.Close(); iBlankOpen = EFalse; }
    if (iListening) { iListen.Close(); iListening = EFalse; Log(_L8("listener closed")); }
}

void CServer::DoCancel()
{
    iListen.CancelAccept();
}

void CServer::RunL()
{
    TInt e = iStatus.Int();
    if (e != KErrNone) {
        Log(_L8("accept failed %d"), e);
        if (iBlankOpen) { iBlank.Close(); iBlankOpen = EFalse; }
        if (e == KErrCancel || iYielded) return;
        ArmAccept();
        return;
    }
    RSocket sock = iBlank;      // the accepted connection
    iBlankOpen = EFalse;
    CConn* c = NULL;
    TRAPD(err, c = CConn::NewL(*this, sock));
    if (err != KErrNone) {
        sock.Close();
        Log(_L8("client setup failed %d"), err);
    } else {
        if (iClient) {
            // one client at a time: the newcomer (a reconnecting PC, the USB
            // relay) replaces the old connection
            Log(_L8("new client replaces the old one"));
            CConn* old = iClient;
            iClient = NULL;
            old->Cancel();
            delete old;
        }
        iClient = c;
        Log(_L8("client connected"));
        c->Start();
    }
    ArmAccept();
}

void CServer::ConnDead(CConn* aConn)
{
    if (iClient == aConn) iClient = NULL;
    if (iDeadConns.Find(aConn) < 0 && iDeadConns.Append(aConn) != KErrNone) {
        // cannot defer: it is already closed, leak it rather than delete it
        // inside its own RunL
    }
    iReaper->CallBack();
}

TInt CServer::ReapCb(TAny* aSelf)
{
    CServer* s = (CServer*)aSelf;
    s->iDeadConns.ResetAndDestroy();
    return 0;
}

void CServer::Yield()
{
    Log(_L8("the SymbioLink app started: handing the port over"));
    iYielded = ETrue;
    if (iClient) {
        CConn* c = iClient;
        iClient = NULL;
        delete c;
    }
    CloseListener();
}

// Logs the phone's IPv4 addresses once the access point is up (where to
// connect when UDP discovery is blocked).
void CServer::LogAddresses()
{
    iAddrLogged = ETrue;
    RSocket s;
    if (s.Open(iSs, KAfInet, KSockDatagram, KProtocolInetUdp, iConn) != KErrNone) return;
    if (s.SetOpt(KSoInetEnumInterfaces, KSolInetIfCtrl) == KErrNone) {
        TPckgBuf<TSoInetInterfaceInfo> info;
        while (s.GetOpt(KSoInetNextInterface, KSolInetIfCtrl, info) == KErrNone) {
            TInetAddr a = info().iAddress;
            if (a.Family() != KAfInet && !a.IsV4Mapped()) continue;
            if (a.Address() == 0 || a.IsLoopback()) continue;
            TBuf<48> t;
            a.Output(t);
            TBuf8<48> t8;
            t8.Copy(t);
            Log(_L8("address %S port %d"), &t8, iPort);
        }
    }
    s.Close();
}

void CServer::Announce()
{
    if (!iConnUp || !iListening) return;
    if (!iUdpOpen) {
        if (iUdp.Open(iSs, KAfInet, KSockDatagram, KProtocolInetUdp, iConn) != KErrNone) return;
        iUdpOpen = ETrue;
    }
    TJsonW w;
    w.BeginObj();
    w.KStr8(_L8("magic"), _L8("symbiolink"));
    w.KInt(_L8("proto"), 1);
    w.KInt(_L8("port"), iPort);
    w.KStr8(_L8("name"), _L8("symbiolink"));
    w.KStr8(_L8("model"), iModel);
    w.KStr8(_L8("id"), iAuth->PhoneId());
    w.KInt(_L8("auth"), 1);
    w.KInt(_L8("daemon"), 1);
    w.EndObj();
    if (w.Error() == KErrNone) {
        TInetAddr to(KInetAddrBroadcast, KAnnouncePort);
        TRequestStatus st;
        iUdp.SendTo(w.Des(), to, 0, st);
        User::WaitForRequest(st);
        if (st.Int() != KErrNone && iTicks % 120 == 0) Log(_L8("announce failed %d"), st.Int());
    }
    w.Close();
}

TInt CServer::TickCb(TAny* aSelf)
{
    ((CServer*)aSelf)->Tick();
    return 1;
}

void CServer::Tick()
{
    iTicks++;
    if (iTicks % 10 == 0 && FileExists(KOffFlag)) {
        Quit(_L8("C:\\Data\\symbiolinkd_off.txt exists"));
        return;
    }
    if (iTicks % 2 == 0 && Updating()) {
        Quit(_L8("self-update running (symbiolink_updater.exe)"));
        return;
    }
    // hand-over with the PyS60 app: check every 0.5 s while serving (the app
    // needs the port before its first listen retry), every 1 s otherwise
    if (!iDev && (!iYielded || iTicks % 2 == 0)) {
        TBool app = ProcessRunning(KAppPattern, KAppUid);
        if (app && !iYielded) Yield();
        else if (!app && iYielded) {
            Log(_L8("the SymbioLink app exited: serving again"));
            iYielded = EFalse;
            StartRelay();
            OpenListener();
        }
    }
    if (iYielded) return;
    if (!iListening && iTicks % 4 == 0) OpenListener();
    if (!iConnUp && !iConnStarting && iTicks >= iWifiNextTry) StartWifi();
    if (iConnUp && !iAddrLogged) LogAddresses();
    if (iTicks % 10 == 0 && !iDev) Announce();
    if (iClient && iClient->Authed())
        User::ResetInactivityTime();   // keys are swallowed while the display is off
}

// =================================================================== main
static void MainL()
{
    RMutex mutex;
    TInt err = mutex.CreateGlobal(KMutexName);
    if (err == KErrAlreadyExists) {
        return;               // already running (started by the app and at boot)
    }
    User::LeaveIfError(err);
    CleanupClosePushL(mutex);
    if (Updating()) {
        Log(_L8("%S: self-update running, exit"), &KServer);
        CleanupStack::PopAndDestroy(&mutex);
        return;
    }
    if (gFs && FileExists(KUpdatingFlag)) {
        // an updater that never finished (the phone rebooted): undo its marks
        TBool offToo = EFalse;
        RFile f;
        if (f.Open(*gFs, KUpdatingFlag, EFileRead | EFileShareAny) == KErrNone) {
            TBuf8<32> t;
            if (f.Read(t) == KErrNone && t.Find(_L8("off-created")) >= 0) offToo = ETrue;
            f.Close();
        }
        gFs->Delete(KUpdatingFlag);
        if (offToo) gFs->Delete(KOffFlag);
        TPtrC8 extra(offToo ? _L8(" and the off switch it set") : _L8(""));
        Log(_L8("%S: removed a stale self-update mark%S"), &KServer, &extra);
    }
    if (FileExists(KOffFlag)) {
        Log(_L8("%S: off (C:\\Data\\symbiolinkd_off.txt), exit"), &KServer);
        CleanupStack::PopAndDestroy(&mutex);
        return;
    }
    if (UptimeS() < KBootWindowS && FileExists(KBootOffFlag)) {
        Log(_L8("%S: started at boot but boot start is off, exit"), &KServer);
        CleanupStack::PopAndDestroy(&mutex);
        return;
    }
    CrcInit();
    User::LeaveIfError(RFbsSession::Connect());
    CActiveScheduler* sched = new (ELeave) CActiveScheduler;
    CleanupStack::PushL(sched);
    CActiveScheduler::Install(sched);
    CServer* srv = CServer::NewL();
    CleanupStack::PushL(srv);
    srv->StartL();
    CActiveScheduler::Start();
    CleanupStack::PopAndDestroy(srv);
    CleanupStack::PopAndDestroy(sched);
    RFbsSession::Disconnect();
    Log(_L8("%S stopped"), &KServer);
    CleanupStack::PopAndDestroy(&mutex);
}

GLDEF_C TInt E32Main()
{
    CTrapCleanup* cleanup = CTrapCleanup::New();
    RFs fs;
    if (fs.Connect() == KErrNone)
        gFs = &fs;
    TRAPD(err, MainL());
    if (err != KErrNone)
        Log(_L8("fatal leave %d"), err);
    gFs = NULL;
    fs.Close();
    delete cleanup;
    return err;
}
