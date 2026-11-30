// swisilent.cpp - see swisilent.h. Shared by _symbiolink.pyd and
// symbiolink_updater.exe; both build it from phone/native/common.
#include <e32base.h>
#include <swinstapi.h>
#include <swinstdefs.h>
#include "swisilent.h"

/*
 * The silent installer is reached through RLibrary and export ordinals, not
 * linked: swinstcli.dso in the FP1 SDK lacks RSWInstSilentLauncher, and a
 * missing import would stop the whole .pyd from loading on an older phone.
 * Ordinals from the S60 3.2 SWInstallerLauncherAPI swinstcli.dso (the six
 * that also appear in the FP1 SDK's stub dso have the same numbers there):
 *   8  RSWInstLauncher::SilentInstall(const TDesC&, const TDesC8&)
 *   11 RSWInstLauncher::SilentUninstall(const TUid&, const TDesC8&, const TDesC8&)
 *   13 RSWInstLauncher::Close()
 *   31 RSWInstSilentLauncher::Connect()
 *   32 RSWInstSilentLauncher::RSWInstSilentLauncher()   (C1)
 * ARM EABI passes "this" as the first argument, so plain function pointers
 * with an explicit object pointer call the member functions.
 */
typedef void* (*TSwiCtor)(void*);
typedef TInt (*TSwiConnect)(void*);
typedef void (*TSwiClose)(void*);
typedef TInt (*TSwiSilentInstall)(void*, const TDesC&, const TDesC8&);
typedef TInt (*TSwiSilentUninstall)(void*, const TUid&, const TDesC8&, const TDesC8&);

class TSwiApi
    {
public:
    RLibrary iLib;
    TSwiCtor iCtor;
    TSwiConnect iConnect;
    TSwiClose iClose;
    TSwiSilentInstall iInstall;
    TSwiSilentUninstall iUninstall;
    TInt Open()
        {
        TInt e = iLib.Load(_L("swinstcli.dll"));
        if (e != KErrNone) return e;
        iInstall = (TSwiSilentInstall)iLib.Lookup(8);
        iUninstall = (TSwiSilentUninstall)iLib.Lookup(11);
        iClose = (TSwiClose)iLib.Lookup(13);
        iConnect = (TSwiConnect)iLib.Lookup(31);
        iCtor = (TSwiCtor)iLib.Lookup(32);
        if (!iInstall || !iUninstall || !iClose || !iConnect || !iCtor)
            { iLib.Close(); return KErrNotSupported; }
        return KErrNone;
        }
    };

// Room for an RSWInstSilentLauncher (the class is a few words; be generous).
const TInt KSwiObjectWords = 64;

static TInt DoSwi(TInt aWhat, const TDesC* aPath, TChar aDrive, TBool aOverwrite, TUint aUid,
                  TBool aKillApp)
{
    __ASSERT_COMPILE(sizeof(SwiUI::RSWInstSilentLauncher) <= KSwiObjectWords * 4);
    TSwiApi api;
    TInt e = api.Open();
    if (e != KErrNone) return e;
    TUint32* obj = new TUint32[KSwiObjectWords];
    if (!obj) { api.iLib.Close(); return KErrNoMemory; }
    Mem::FillZ(obj, KSwiObjectWords * 4);
    api.iCtor(obj);
    e = api.iConnect(obj);
    if (e == KErrNone) {
        if (aWhat == 0) {
            SwiUI::TInstallOptions opts;
            opts.iUpgrade = SwiUI::EPolicyAllowed;
            opts.iOptionalItems = SwiUI::EPolicyAllowed;
            opts.iOCSP = SwiUI::EPolicyNotAllowed;
            opts.iIgnoreOCSPWarnings = SwiUI::EPolicyAllowed;
            opts.iUntrusted = SwiUI::EPolicyAllowed;
            opts.iPackageInfo = SwiUI::EPolicyAllowed;
            opts.iCapabilities = SwiUI::EPolicyAllowed;
            opts.iKillApp = aKillApp ? SwiUI::EPolicyAllowed : SwiUI::EPolicyNotAllowed;
            opts.iOverwrite = aOverwrite ? SwiUI::EPolicyAllowed : SwiUI::EPolicyNotAllowed;
            opts.iDownload = SwiUI::EPolicyNotAllowed;
            opts.iDrive = aDrive;
            opts.iUsePhoneLang = ETrue;
            opts.iUpgradeData = SwiUI::EPolicyAllowed;
            SwiUI::TInstallOptionsPckg pckg(opts);
            e = api.iInstall(obj, *aPath, pckg);
        } else {
            SwiUI::TUninstallOptions opts;
            opts.iKillApp = SwiUI::EPolicyAllowed;
            opts.iBreakDependency = SwiUI::EPolicyAllowed;
            SwiUI::TUninstallOptionsPckg pckg(opts);
            TUid uid = TUid::Uid(aUid);
            e = api.iUninstall(obj, uid, pckg, SwiUI::KSisxMimeType);
        }
        api.iClose(obj);
    }
    delete[] obj;
    api.iLib.Close();
    return e;
}

TInt SwiSilentInstall(const TDesC& aPath, TChar aDrive, TBool aOverwrite, TBool aKillApp)
{
    return DoSwi(0, &aPath, aDrive, aOverwrite, 0, aKillApp);
}

TInt SwiSilentUninstall(TUint aUid)
{
    return DoSwi(1, NULL, TChar('C'), EFalse, aUid, ETrue);
}

