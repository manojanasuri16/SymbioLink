// slauth.h - symbiolinkd side of SymbioLink pairing/authentication: the same
// files and the same HMAC-MD5 challenge-response as phone/server/auth.py.
// Pairing itself (SPAKE2, 2048-bit modexp) is left to the PyS60 app.
#ifndef SLAUTH_H
#define SLAUTH_H

#include <e32base.h>
#include <f32file.h>

class CMD5;

class CSlAuth : public CBase
{
public:
    static CSlAuth* NewL(RFs& aFs);
    ~CSlAuth();

    // 32 hex chars of fresh randomness (aBytes bytes -> 2*aBytes chars)
    void RandomHex(TDes8& aOut, TInt aBytes);
    void Stir(TUint aExtra);

    const TDesC8& PhoneId() const { return iPhoneId; }
    const TDesC8& RelayToken() const { return iToken; }
    // Re-reads symbiolink_keys.txt. Returns the number of paired PCs.
    TInt LoadKeys();
    TInt KeyCount() const { return iPcIds.Count(); }
    // key (32 hex) and name for a pc id; KErrNotFound when not paired
    TInt KeyFor(const TDesC8& aPcId, TDes8& aKeyHex, TDes8& aName) const;
    const TDesC8& PcIdAt(TInt aIndex) const { return *iPcIds[aIndex]; }
    const TDesC8& NameAt(TInt aIndex) const { return *iNames[aIndex]; }

    // HMAC-MD5(key, "auth1|C|n|I|P") and HMAC-MD5(key, "auth2|n|C|P|I"),
    // both as 32 lower-case hex chars.
    void AuthMacs(const TDesC8& aKeyHex, const TDesC8& aChallenge, const TDesC8& aNonce,
                  const TDesC8& aPcId, TDes8& aPcMac, TDes8& aPhoneMac);

    static TBool CleanId(const TDesC8& aIn, TInt aMaxLen);
    static TBool Same(const TDesC8& aA, const TDesC8& aB);

private:
    CSlAuth(RFs& aFs) : iFs(aFs) {}
    void ConstructL();
    void LoadIds();
    void HmacMd5(const TDesC8& aKey, const TDesC8& aMsg, TDes8& aOut16);

    RFs& iFs;
    CMD5* iMd5;
    TBuf8<16> iPool;
    TUint iCounter;
    TBuf8<16> iPhoneId;
    TBuf8<32> iToken;
    TFileName iDir;              // folder holding the id and keys files
    RPointerArray<HBufC8> iPcIds;
    RPointerArray<HBufC8> iKeys;
    RPointerArray<HBufC8> iNames;
};

#endif
