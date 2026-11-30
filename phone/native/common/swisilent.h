// swisilent.h - silent install/uninstall through RSWInstSilentLauncher,
// loaded by ordinal from swinstcli.dll. Shared by _symbiolink.pyd and
// symbiolink_updater.exe (see swisilent.cpp). The caller needs TrustedUI.
#ifndef SYMBIOLINK_SWISILENT_H
#define SYMBIOLINK_SWISILENT_H

#include <e32std.h>

// Installs aPath to aDrive ('C' or 'E'). Returns the installer's error code.
// aKillApp: let the installer close running apps of the packages it replaces
// (EPolicyAllowed). symbiolink_updater.exe passes EFalse: it has already
// stopped the app and relay, and with kill allowed the installer could close
// the updater itself (the install's own client) and the install aborts.
TInt SwiSilentInstall(const TDesC& aPath, TChar aDrive, TBool aOverwrite,
                      TBool aKillApp = ETrue);
// Uninstalls the package with UID aUid.
TInt SwiSilentUninstall(TUint aUid);

#endif
