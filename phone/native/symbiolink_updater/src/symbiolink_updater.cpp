// symbiolink_updater.exe - replaces the running SymbioLink app with a new SIS.
//
// The PyS60 app cannot install its own package while it runs (the installer
// fails with KSWInstErrFileInUse, -30477). So the app starts this exe and
// exits:
//
//   symbiolink_updater.exe "<sis path> <drive letter> <app uid hex>"
//
//  1. single instance (global mutex)
//  2. marks the update: C:\Data\symbiolink_updating.txt, plus
//     C:\Data\symbiolinkd_off.txt when it was not there (even a 0.6.0
//     symbiolinkd honours that one and exits at once). symbiolinkd 0.6.1+
//     and the app 0.6.1+ also refuse to run while this process exists.
//  3. stops everything of the SymbioLink package: symbiolinkd.exe
//     (0xE7A3D5FB) is killed on every poll (an app 0.6.0 restarts it while
//     it exits: the 0.6.0 -> 0.6.1 reboot), the app (0xE7A3D601, ALL
//     instances) and the relay symbiolink_usb.exe (0xE7A3D5F8) get 30 s to
//     exit and are then killed (RProcess::Kill, needs PowerMgmt). Then all
//     three must stay gone for 2 s in a row; if they cannot be stopped
//     within 15 s nothing is installed.
//  4. checks the SIS does not contain the updater's own package 0xE7A3D5F9
//     (an embedded copy makes the installer close this exe mid-install:
//     the 0.5.1 failure), then silent install (common/swisilent.cpp) with
//     kill-app NOT allowed: nothing of ours runs any more, and the installer
//     closing a running package exe itself is what rebooted an N82 (0.6.0
//     -> 0.6.1 with symbiolinkd and the relay running). On "file in use"
//     (-30477) everything is stopped again and the install retried once.
//  5. removes the marks, starts the app unless the installer already did
//     (--runinstall; starting it again made two instances) and starts
//     symbiolinkd.exe (it waits while the app runs), then exits
//
// Log: E:\symbiolink_updater_log.txt, else C:\Data\symbiolink_updater_log.txt.
// UID3 0xE7A3D5F9 (UIDS.md); its SIS package has the same UID.

#include <e32base.h>
#include <e32std.h>
#include <f32file.h>
#include <apgcli.h>
#include <apacmdln.h>
#include <ezlib.h>
#include "swisilent.h"

_LIT(KMutexName, "symbiolink_updater_E7A3D5F9");
_LIT(KLog1, "E:\\symbiolink_updater_log.txt");
_LIT(KLog2, "C:\\Data\\symbiolink_updater_log.txt");
_LIT(KAppExe, "SymbioLink_0xe7a3d601.exe");
_LIT8(KVersion, "symbiolink_updater 0.6.1");
_LIT(KUpdatingFlag, "C:\\Data\\symbiolink_updating.txt");
_LIT(KDaemonOffFlag, "C:\\Data\\symbiolinkd_off.txt");

const TUint KAppSid = 0xE7A3D601;
const TUint KRelaySid = 0xE7A3D5F8;
const TUint KDaemonSid = 0xE7A3D5FB;
_LIT(KDaemonExe, "symbiolinkd.exe");
const TUint KUpdaterUid = 0xE7A3D5F9;
const TInt KPollUs = 500000;
const TInt KWaitPolls = 60;         // 60 x 500 ms = 30 s
const TInt KStopPolls = 30;         // 30 x 500 ms = 15 s to make it stick
const TInt KQuietPolls = 4;         // 4 x 500 ms = 2 s with nothing running
const TInt KErrSwiFileInUse = -30477;

// ------------------------------------------------------------------ logging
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

// ------------------------------------------------------------ processes
// Counts live processes with SID aSid; kills them when aKill.
static TInt CountProcs(TUint aSid, TBool aKill)
{
    TInt n = 0;
    TFindProcess find(_L("*"));
    TFullName name;
    while (find.Next(name) == KErrNone) {
        RProcess p;
        if (p.Open(find) != KErrNone)
            continue;
        if ((TUint)p.SecureId().iId == aSid && p.ExitType() == EExitPending) {
            n++;
            if (aKill) {
                TBuf8<KMaxFullName> n8;
                n8.Copy(name.Left(Min(name.Length(), 200)));
                Log(_L8("killing %S"), &n8);
                p.Kill(KErrNone);
            }
        }
        p.Close();
    }
    return n;
}

static TInt CountAll(TBool aKill)
{
    return CountProcs(KDaemonSid, aKill) + CountProcs(KAppSid, aKill) +
           CountProcs(KRelaySid, aKill);
}

// ETrue when the app (every instance), the relay and symbiolinkd are gone
// and stay gone for KQuietPolls polls.
static TBool StopAll()
{
    TInt i;
    for (i = 0; i < KWaitPolls; i++) {
        // symbiolinkd never exits on its own, and an app 0.6.0 that leaves
        // for the update starts it again: kill it on every poll
        CountProcs(KDaemonSid, ETrue);
        TInt a = CountProcs(KAppSid, EFalse);
        TInt r = CountProcs(KRelaySid, EFalse);
        if (a == 0 && r == 0) {
            Log(_L8("app and relay gone after %d ms"), i * KPollUs / 1000);
            break;
        }
        User::After(KPollUs);
    }
    if (i == KWaitPolls)
        Log(_L8("still running after 30 s, killing"));
    TInt quiet = 0;
    for (i = 0; i < KStopPolls; i++) {
        TInt n = CountAll(ETrue);
        if (n == 0) {
            if (++quiet >= KQuietPolls) {
                Log(_L8("app, relay and symbiolinkd all stopped"));
                return ETrue;
            }
        } else {
            quiet = 0;
        }
        User::After(KPollUs);
    }
    Log(_L8("could not stop the app/relay/symbiolinkd (%d left)"), CountAll(EFalse));
    return EFalse;
}

static TBool gOffCreated = EFalse;

static void ClearFlags()
{
    if (!gFs) return;
    if (gOffCreated)
        gFs->Delete(KDaemonOffFlag);
    gOffCreated = EFalse;
    gFs->Delete(KUpdatingFlag);
}

static TInt WriteFlag(const TDesC& aPath, const TDesC8& aText)
{
    if (!gFs) return KErrNotReady;
    gFs->MkDirAll(aPath);
    RFile f;
    TInt e = f.Replace(*gFs, aPath, EFileWrite);
    if (e != KErrNone) return e;
    e = f.Write(aText);
    f.Close();
    return e;
}

static TBool Exists(const TDesC& aPath)
{
    TEntry e;
    return gFs && gFs->Entry(aPath, e) == KErrNone;
}

// Waits up to aMs for an app process (the installer's --runinstall start).
static TBool AppAppears(TInt aMs)
{
    for (TInt t = 0; t <= aMs; t += KPollUs / 1000) {
        if (CountProcs(KAppSid, EFalse) > 0)
            return ETrue;
        User::After(KPollUs);
    }
    return EFalse;
}

// ------------------------------------------------------------- SIS check
// Reads the SISField header at aPos: type, data offset and data length.
static TInt ReadField(RFile& aFile, TInt aPos, TUint32& aType, TInt& aData, TInt& aLen)
{
    TBuf8<12> h;
    TInt e = aFile.Read(aPos, h, 12);
    if (e != KErrNone) return e;
    if (h.Length() < 8) return KErrCorrupt;
    const TUint8* p = h.Ptr();
    aType = p[0] | (p[1] << 8) | (p[2] << 16) | (p[3] << 24);
    TUint32 len = p[4] | (p[5] << 8) | (p[6] << 16) | (p[7] << 24);
    if (len & 0x80000000u) return KErrTooBig;      // > 2 GB: not a controller
    aLen = (TInt)len;
    aData = aPos + 8;
    return KErrNone;
}

static TUint32 Le32(const TUint8* p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((TUint32)p[3] << 24);
}

// KErrNone when the SIS has no package aUid (outer or embedded),
// KErrAlreadyExists when it has, another error when it cannot be read.
// Minimal parse: SISContents (12) -> SISCompressed (3) controller, inflated
// with ezlib; every SISInfo (14) whose first field is SISUid (9) is a package.
static TInt SisHasPackage(const TDesC& aPath, TUint aUid)
{
    RFile f;
    TInt e = f.Open(*gFs, aPath, EFileRead | EFileShareReadersOnly);
    if (e != KErrNone) return e;
    TUint32 type = 0;
    TInt data = 0, len = 0;
    e = ReadField(f, 16, type, data, len);
    if (e == KErrNone && type != 12) e = KErrCorrupt;
    TInt end = data + len, pos = data;
    TUint8* raw = NULL;
    TUint8* ctrl = NULL;
    TInt ctrlLen = 0;
    while (e == KErrNone && pos + 8 <= end) {
        e = ReadField(f, pos, type, data, len);
        if (e != KErrNone) break;
        if (type == 3) {
            if (len < 12 || len > 0x100000) { e = KErrCorrupt; break; }
            raw = (TUint8*)User::Alloc(len);
            if (!raw) { e = KErrNoMemory; break; }
            TPtr8 rp(raw, len);
            e = f.Read(data, rp, len);
            if (e == KErrNone && rp.Length() != len) e = KErrCorrupt;
            if (e != KErrNone) break;
            TUint32 algo = Le32(raw);
            TUint32 full = Le32(raw + 4);
            if (Le32(raw + 8) != 0 || full > 0x400000) { e = KErrTooBig; break; }
            if (algo == 0) {
                ctrl = raw + 12;
                ctrlLen = len - 12;
            } else {
                ctrl = (TUint8*)User::Alloc(full ? full : 1);
                if (!ctrl) { e = KErrNoMemory; break; }
                uLongf outLen = full;
                if (uncompress(ctrl, &outLen, raw + 12, len - 12) != Z_OK) {
                    e = KErrCorrupt;
                    break;
                }
                ctrlLen = outLen;
            }
            break;
        }
        pos = (data + len + 3) & ~3;
    }
    f.Close();
    TInt found = 0;
    if (e == KErrNone && ctrl == NULL)
        e = KErrCorrupt;
    if (e == KErrNone) {
        for (TInt i = 8; i + 12 <= ctrlLen; i += 4) {
            if (Le32(ctrl + i) == 9 && Le32(ctrl + i + 4) == 4 &&
                Le32(ctrl + i - 8) == 14 && Le32(ctrl + i + 8) == aUid) {
                found = 1;
                break;
            }
        }
    }
    if (ctrl && (raw == NULL || ctrl != raw + 12))
        User::Free(ctrl);
    User::Free(raw);
    if (e != KErrNone) return e;
    return found ? KErrAlreadyExists : KErrNone;
}

static TInt StartApp(TUint aUid)
{
    RApaLsSession ls;
    TInt e = ls.Connect();
    if (e == KErrNone) {
        TApaAppInfo* info = new TApaAppInfo;
        if (!info) {
            e = KErrNoMemory;
        } else {
            // the app list is rebuilt after an install; retry for a while
            for (TInt i = 0; i < 20; i++) {
                e = ls.GetAppInfo(*info, TUid::Uid(aUid));
                if (e == KErrNone)
                    break;
                User::After(KPollUs);
            }
            if (e == KErrNone) {
                CApaCommandLine* cmd = NULL;
                TRAP(e, {
                    cmd = CApaCommandLine::NewLC();
                    cmd->SetExecutableNameL(info->iFullName);
                    cmd->SetCommandL(EApaCommandRun);
                    User::LeaveIfError(ls.StartApp(*cmd));
                    CleanupStack::PopAndDestroy(cmd);
                });
            }
            delete info;
        }
        ls.Close();
    }
    Log(_L8("StartApp 0x%x -> %d"), aUid, e);
    if (e != KErrNone) {
        RProcess p;
        e = p.Create(KAppExe, KNullDesC);
        if (e == KErrNone) {
            p.Resume();
            p.Close();
        }
        Log(_L8("RProcess::Create app exe -> %d"), e);
    }
    return e;
}

// ------------------------------------------------------------------ main
static void MainL()
{
    RMutex mutex;
    TInt err = mutex.CreateGlobal(KMutexName);
    if (err == KErrAlreadyExists) {
        Log(_L8("already running, exit"));
        return;
    }
    User::LeaveIfError(err);
    CleanupClosePushL(mutex);

    // args: "<sis path> <drive letter> <app uid hex>"; the path may contain
    // spaces, so the last two words are taken from the end.
    HBufC* cmdBuf = HBufC::NewLC(User::CommandLineLength());
    TPtr cmd = cmdBuf->Des();
    User::CommandLine(cmd);
    cmd.TrimAll();
    TBuf8<256> cmd8;
    cmd8.Copy(cmd.Left(Min(cmd.Length(), 250)));
    Log(_L8("%S starting, args '%S'"), &KVersion, &cmd8);

    TUint uid = KAppSid;
    TChar drive('C');
    TPtrC path(cmd);
    TInt sp = cmd.LocateReverse(' ');
    if (sp > 0) {
        TLex lex(cmd.Mid(sp + 1));
        TPtrC hex = cmd.Mid(sp + 1);
        if (hex.Length() > 2 && hex[0] == '0' && (hex[1] == 'x' || hex[1] == 'X'))
            lex.Assign(hex.Mid(2));
        TUint v = 0;
        if (lex.Val(v, EHex) == KErrNone && v != 0)
            uid = v;
        TPtrC rest = cmd.Left(sp);
        TInt sp2 = rest.LocateReverse(' ');
        if (sp2 > 0 && rest.Length() - sp2 == 2) {
            drive = rest[sp2 + 1];
            drive.UpperCase();
            path.Set(rest.Left(sp2));
        } else {
            path.Set(rest);
        }
    }
    if (!(drive == 'C' || drive == 'E'))
        drive = 'C';

    // Mark the update so nothing of ours starts or serves meanwhile.
    if (!Exists(KDaemonOffFlag)) {
        gOffCreated = WriteFlag(KDaemonOffFlag,
            _L8("symbiolink_updater: self-update running (removed when it ends)\r\n")) == KErrNone;
    }
    WriteFlag(KUpdatingFlag, gOffCreated ? _L8("off-created\r\n") : _L8("update\r\n"));

    TBool stopped = StopAll();

    TInt res = KErrArgument;
    if (!stopped) {
        res = KErrInUse;
        Log(_L8("not installing: SymbioLink is still running"));
    } else if (path.Length() > 0) {
        TEntry entry;
        res = gFs ? gFs->Entry(path, entry) : KErrNotReady;
        if (res == KErrNone) {
            TInt chk = SisHasPackage(path, KUpdaterUid);
            if (chk == KErrAlreadyExists) {
                // The installer would close this exe to replace package
                // 0xE7A3D5F9 and the install aborts half way (0.5.1).
                Log(_L8("refusing: the SIS embeds the updater package 0x%x; "
                        "send the app-only SymbioLink-app.sis"), KUpdaterUid);
                res = KErrNotSupported;
            } else {
                if (chk != KErrNone)
                    Log(_L8("SIS check failed (%d), installing anyway"), chk);
                Log(_L8("installing to %c: (%d bytes), nothing of SymbioLink running"),
                    (TUint)drive, entry.iSize);
                TRAPD(trapped, res = SwiSilentInstall(path, drive, ETrue, EFalse));
                if (trapped != KErrNone)
                    res = trapped;
                if (res == KErrSwiFileInUse) {
                    Log(_L8("install result %d (file in use): stopping everything, retrying once"), res);
                    if (StopAll()) {
                        TRAP(trapped, res = SwiSilentInstall(path, drive, ETrue, EFalse));
                        if (trapped != KErrNone)
                            res = trapped;
                    }
                }
            }
        }
    }
    Log(_L8("install result %d"), res);

    ClearFlags();

    // --runinstall makes the installer start the app itself after a good
    // install; a second start here gave two app instances (0.6.0).
    if (res == KErrNone && AppAppears(6000))
        Log(_L8("the installer started the app"));
    else
        StartApp(uid);
    {
        RProcess d;
        TInt de = d.Create(KDaemonExe, KNullDesC);
        if (de == KErrNone) { d.Resume(); d.Close(); }
        Log(_L8("start symbiolinkd -> %d"), de);
    }
    Log(_L8("updater done"));
    CleanupStack::PopAndDestroy(cmdBuf);
    CleanupStack::PopAndDestroy(&mutex);
}

GLDEF_C TInt E32Main()
{
    __UHEAP_MARK;
    CTrapCleanup* cleanup = CTrapCleanup::New();
    RFs fs;
    if (fs.Connect() == KErrNone)
        gFs = &fs;
    TRAPD(err, MainL());
    if (err != KErrNone) {
        Log(_L8("updater fatal leave %d, starting app anyway"), err);
        ClearFlags();
        TRAP_IGNORE(StartApp(KAppSid));
    }
    gFs = NULL;
    fs.Close();
    delete cleanup;
    __UHEAP_MARKEND;
    return err;
}
