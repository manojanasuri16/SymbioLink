// slauth.cpp - see slauth.h. Files (shared with phone/server/auth.py, which
// writes them):
//   <dir>symbiolink_id.txt    "<phone id 16 hex> <relay token 32 hex>\n"
//   <dir>symbiolink_keys.txt  "<pc id> <key 32 hex> <name>\n" per paired PC
// <dir> is the first of C:\private\e7a3d601\ (the app's private folder; the
// daemon reads it with AllFiles) and C:\Data\symbiolink\ that has the id file.
// When neither has one (the app never ran), the daemon creates it in the
// app's private folder, so the app later picks up the same phone id and relay
// token.

#include "slauth.h"
#include <hash.h>
#include <e32math.h>
#include <hal.h>

_LIT(KDir1, "C:\\private\\e7a3d601\\");
_LIT(KDir2, "C:\\Data\\symbiolink\\");
_LIT(KIdName, "symbiolink_id.txt");
_LIT(KKeysName, "symbiolink_keys.txt");
_LIT(KSeedName, "symbiolink_seed.bin");

static void ToHex(const TDesC8& aBin, TDes8& aOut)
{
    aOut.Zero();
    for (TInt i = 0; i < aBin.Length(); i++)
        aOut.AppendFormat(_L8("%02x"), (TUint)aBin[i]);
}

static TInt FromHex(const TDesC8& aHex, TDes8& aOut)
{
    aOut.Zero();
    if (aHex.Length() % 2) return KErrArgument;
    for (TInt i = 0; i + 1 < aHex.Length(); i += 2) {
        TLex8 lex(aHex.Mid(i, 2));
        TUint v = 0;
        if (lex.Val(v, EHex) != KErrNone) return KErrArgument;
        if (aOut.Length() >= aOut.MaxLength()) return KErrOverflow;
        aOut.Append((TUint8)v);
    }
    return KErrNone;
}

CSlAuth* CSlAuth::NewL(RFs& aFs)
{
    CSlAuth* self = new (ELeave) CSlAuth(aFs);
    CleanupStack::PushL(self);
    self->ConstructL();
    CleanupStack::Pop(self);
    return self;
}

CSlAuth::~CSlAuth()
{
    delete iMd5;
    iPcIds.ResetAndDestroy();
    iKeys.ResetAndDestroy();
    iNames.ResetAndDestroy();
}

void CSlAuth::ConstructL()
{
    iMd5 = CMD5::NewL();
    iPool.Copy(iMd5->Hash(_L8("symbiolinkd pool")));
    // seed: the app's saved pool, the clock, counters, free RAM
    for (TInt d = 0; d < 2; d++) {
        TFileName p(d == 0 ? KDir1() : KDir2());
        p.Append(KSeedName);
        RFile f;
        if (f.Open(iFs, p, EFileRead | EFileShareAny) == KErrNone) {
            TBuf8<64> seed;
            f.Read(seed);
            f.Close();
            iMd5->Reset();
            iMd5->Update(iPool);
            iPool.Copy(iMd5->Final(seed));
        }
    }
    for (TInt i = 0; i < 32; i++) {
        Stir(User::FastCounter() ^ (TUint)i);
        User::AfterHighRes(97);
    }
    TInt ram = 0;
    HAL::Get(HALData::EMemoryRAMFree, ram);
    Stir((TUint)ram);
    LoadIds();
    LoadKeys();
}

void CSlAuth::Stir(TUint aExtra)
{
    TTime now;
    now.UniversalTime();
    TInt64 t = now.Int64();
    TUint32 seed = (TUint32)(t & 0xFFFFFFFF);
    TUint32 parts[6];
    parts[0] = aExtra;
    parts[1] = (TUint32)(t & 0xFFFFFFFF);
    parts[2] = (TUint32)(t >> 32);
    parts[3] = User::FastCounter();
    parts[4] = User::NTickCount();
    parts[5] = Math::Random() ^ seed;
    iMd5->Reset();
    iMd5->Update(iPool);
    iPool.Copy(iMd5->Final(TPtrC8((const TUint8*)parts, sizeof(parts))));
}

void CSlAuth::RandomHex(TDes8& aOut, TInt aBytes)
{
    TBuf8<64> raw;
    while (raw.Length() < aBytes && raw.Length() < 48) {
        iCounter++;
        TBuf8<24> tag;
        tag.Format(_L8("out%u"), iCounter);
        iMd5->Reset();
        iMd5->Update(iPool);
        raw.Append(iMd5->Final(tag));
        Stir(iCounter);
    }
    raw.SetLength(Min(aBytes, raw.Length()));
    ToHex(raw, aOut);
}

TBool CSlAuth::CleanId(const TDesC8& aIn, TInt aMaxLen)
{
    if (aIn.Length() < 8 || aIn.Length() > aMaxLen) return EFalse;
    for (TInt i = 0; i < aIn.Length(); i++) {
        TUint c = aIn[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return EFalse;
    }
    return ETrue;
}

TBool CSlAuth::Same(const TDesC8& aA, const TDesC8& aB)
{
    if (aA.Length() != aB.Length()) return EFalse;
    TUint diff = 0;
    for (TInt i = 0; i < aA.Length(); i++) diff |= (TUint)(aA[i] ^ aB[i]);
    return diff == 0;
}

void CSlAuth::LoadIds()
{
    iPhoneId.Zero();
    iToken.Zero();
    for (TInt d = 0; d < 2; d++) {
        TFileName p(d == 0 ? KDir1() : KDir2());
        p.Append(KIdName);
        RFile f;
        if (f.Open(iFs, p, EFileRead | EFileShareAny) != KErrNone) continue;
        TBuf8<128> buf;
        f.Read(buf);
        f.Close();
        TLex8 lex(buf);
        TPtrC8 id = lex.NextToken();
        TPtrC8 tok = lex.NextToken();
        if (CleanId(id, 16) && CleanId(tok, 32)) {
            iPhoneId.Copy(id);
            iToken.Copy(tok);
            iDir.Copy(d == 0 ? KDir1() : KDir2());
            return;
        }
    }
    // None yet: create it where the app looks first.
    RandomHex(iPhoneId, 8);
    RandomHex(iToken, 16);
    for (TInt d = 0; d < 2; d++) {
        TFileName dir(d == 0 ? KDir1() : KDir2());
        iFs.MkDirAll(dir);
        TFileName p(dir);
        p.Append(KIdName);
        RFile f;
        if (f.Replace(iFs, p, EFileWrite | EFileShareAny) != KErrNone) continue;
        TBuf8<64> line;
        line.Format(_L8("%S %S\n"), &iPhoneId, &iToken);
        TInt e = f.Write(line);
        f.Close();
        if (e == KErrNone) {
            iDir.Copy(dir);
            return;
        }
    }
    iDir.Copy(KDir1);
}

TInt CSlAuth::LoadKeys()
{
    iPcIds.ResetAndDestroy();
    iKeys.ResetAndDestroy();
    iNames.ResetAndDestroy();
    TFileName p(iDir);
    p.Append(KKeysName);
    RFile f;
    if (f.Open(iFs, p, EFileRead | EFileShareAny) != KErrNone) return 0;
    TInt size = 0;
    f.Size(size);
    if (size <= 0 || size > 16384) { f.Close(); return 0; }
    HBufC8* buf = HBufC8::New(size);
    if (!buf) { f.Close(); return 0; }
    TPtr8 b = buf->Des();
    f.Read(b);
    f.Close();
    TInt at = 0;
    while (at < b.Length()) {
        TInt nl = b.Mid(at).Locate('\n');
        TPtrC8 line = nl < 0 ? b.Mid(at) : b.Mid(at, nl);
        at = nl < 0 ? b.Length() : at + nl + 1;
        TLex8 lex(line);
        TPtrC8 id = lex.NextToken();
        TPtrC8 key = lex.NextToken();
        TPtrC8 name = lex.NextToken();
        if (!CleanId(id, 32) || !CleanId(key, 32)) continue;
        if (name.Length() == 0) name.Set(_L8("pc"));
        HBufC8* a = id.Alloc();
        HBufC8* k = key.Alloc();
        HBufC8* n = name.Left(40).Alloc();
        if (!a || !k || !n || iPcIds.Append(a) != KErrNone) {
            delete a; delete k; delete n;
            break;
        }
        if (iKeys.Append(k) != KErrNone) { delete k; delete n; iPcIds.Remove(iPcIds.Count() - 1); delete a; break; }
        if (iNames.Append(n) != KErrNone) {
            delete n;
            iKeys.Remove(iKeys.Count() - 1); delete k;
            iPcIds.Remove(iPcIds.Count() - 1); delete a;
            break;
        }
    }
    delete buf;
    return iPcIds.Count();
}

TInt CSlAuth::KeyFor(const TDesC8& aPcId, TDes8& aKeyHex, TDes8& aName) const
{
    for (TInt i = 0; i < iPcIds.Count(); i++) {
        if (*iPcIds[i] == aPcId) {
            aKeyHex.Copy(iKeys[i]->Left(aKeyHex.MaxLength()));
            aName.Copy(iNames[i]->Left(aName.MaxLength()));
            return KErrNone;
        }
    }
    return KErrNotFound;
}

void CSlAuth::HmacMd5(const TDesC8& aKey, const TDesC8& aMsg, TDes8& aOut16)
{
    TBuf8<64> key;
    if (aKey.Length() > 64) key.Copy(iMd5->Hash(aKey));
    else key.Copy(aKey);
    iMd5->Reset();
    key.AppendFill(0, 64 - key.Length());
    TBuf8<64> ipad, opad;
    for (TInt i = 0; i < 64; i++) {
        ipad.Append((TUint8)(key[i] ^ 0x36));
        opad.Append((TUint8)(key[i] ^ 0x5c));
    }
    iMd5->Reset();
    iMd5->Update(ipad);
    TBuf8<16> inner;
    inner.Copy(iMd5->Final(aMsg));
    iMd5->Reset();
    iMd5->Update(opad);
    aOut16.Copy(iMd5->Final(inner));
    iMd5->Reset();
}

void CSlAuth::AuthMacs(const TDesC8& aKeyHex, const TDesC8& aChallenge, const TDesC8& aNonce,
                       const TDesC8& aPcId, TDes8& aPcMac, TDes8& aPhoneMac)
{
    TBuf8<16> key;
    if (FromHex(aKeyHex, key) != KErrNone) key.Zero();
    HBufC8* msg = HBufC8::New(aChallenge.Length() + aNonce.Length() + aPcId.Length()
                              + iPhoneId.Length() + 16);
    if (!msg) { aPcMac.Zero(); aPhoneMac.Zero(); return; }
    TPtr8 m = msg->Des();
    TBuf8<16> mac;
    m.Copy(_L8("auth1|")); m.Append(aChallenge); m.Append('|'); m.Append(aNonce);
    m.Append('|'); m.Append(aPcId); m.Append('|'); m.Append(iPhoneId);
    HmacMd5(key, m, mac);
    ToHex(mac, aPcMac);
    m.Copy(_L8("auth2|")); m.Append(aNonce); m.Append('|'); m.Append(aChallenge);
    m.Append('|'); m.Append(iPhoneId); m.Append('|'); m.Append(aPcId);
    HmacMd5(key, m, mac);
    ToHex(mac, aPhoneMac);
    delete msg;
}
