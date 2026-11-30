// sljson.cpp - JSON for symbiolinkd (see sljson.h). Non-leaving: allocation
// failures make Parse() return NULL / set the writer's error.

#include "sljson.h"

const TInt KMaxDepth = 20;

// ================================================================== reader
class TJsonParser
{
public:
    TJsonParser(const TDesC8& aText) : iP(aText.Ptr()), iEnd(aText.Ptr() + aText.Length()) {}
    CJson* Value(TInt aDepth);
    void Ws() { while (iP < iEnd && (*iP == ' ' || *iP == '\t' || *iP == '\r' || *iP == '\n')) iP++; }
    TBool AtEnd() { Ws(); return iP >= iEnd; }
private:
    HBufC* String();
    HBufC8* KeyString();
    TBool Lit(const char* aWord);
    const TUint8* iP;
    const TUint8* iEnd;
};

TBool TJsonParser::Lit(const char* aWord)
{
    const TUint8* p = iP;
    while (*aWord) {
        if (p >= iEnd || *p != (TUint8)*aWord) return EFalse;
        p++; aWord++;
    }
    iP = p;
    return ETrue;
}

static TInt HexVal(TUint8 c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

// String at iP (on the opening quote) as UTF-16. UTF-8 is decoded by hand
// (BMP + surrogate pairs for 4-byte sequences); \uXXXX escapes are kept as
// UTF-16 code units.
HBufC* TJsonParser::String()
{
    if (iP >= iEnd || *iP != '"') return NULL;
    iP++;
    // upper bound: one UTF-16 unit per input byte
    const TUint8* s = iP;
    while (s < iEnd && *s != '"') { if (*s == '\\') s++; s++; }
    if (s >= iEnd) return NULL;
    HBufC* out = HBufC::New((s - iP) + 1);
    if (!out) return NULL;
    TPtr o = out->Des();
    while (iP < iEnd && *iP != '"') {
        TUint c = *iP++;
        if (c == '\\') {
            if (iP >= iEnd) { delete out; return NULL; }
            TUint e = *iP++;
            switch (e) {
            case 'n': c = '\n'; break;
            case 't': c = '\t'; break;
            case 'r': c = '\r'; break;
            case 'b': c = 8; break;
            case 'f': c = 12; break;
            case 'u': {
                if (iEnd - iP < 4) { delete out; return NULL; }
                TInt v = 0;
                for (TInt i = 0; i < 4; i++) {
                    TInt h = HexVal(iP[i]);
                    if (h < 0) { delete out; return NULL; }
                    v = (v << 4) | h;
                }
                iP += 4;
                c = (TUint)v;
                break;
            }
            default: c = e; break;   // \" \\ \/
            }
            o.Append((TChar)c);
            continue;
        }
        if (c >= 0x80) {
            TInt more = 0;
            if ((c & 0xE0) == 0xC0) { c &= 0x1F; more = 1; }
            else if ((c & 0xF0) == 0xE0) { c &= 0x0F; more = 2; }
            else if ((c & 0xF8) == 0xF0) { c &= 0x07; more = 3; }
            else { c = 0xFFFD; }
            while (more > 0 && iP < iEnd && (*iP & 0xC0) == 0x80) {
                c = (c << 6) | (*iP++ & 0x3F);
                more--;
            }
            if (more > 0) c = 0xFFFD;
            if (c > 0xFFFF) {
                c -= 0x10000;
                if (o.Length() + 2 > o.MaxLength()) { delete out; return NULL; }
                o.Append((TChar)(0xD800 + (c >> 10)));
                o.Append((TChar)(0xDC00 + (c & 0x3FF)));
                continue;
            }
        }
        if (o.Length() >= o.MaxLength()) { delete out; return NULL; }
        o.Append((TChar)c);
    }
    if (iP >= iEnd) { delete out; return NULL; }
    iP++;   // closing quote
    return out;
}

HBufC8* TJsonParser::KeyString()
{
    HBufC* k = String();
    if (!k) return NULL;
    HBufC8* k8 = HBufC8::New(k->Length() > 0 ? k->Length() : 1);
    if (k8) k8->Des().Copy(*k);    // keys are ASCII in SL/1
    delete k;
    return k8;
}

CJson* TJsonParser::Value(TInt aDepth)
{
    if (aDepth > KMaxDepth) return NULL;
    Ws();
    if (iP >= iEnd) return NULL;
    CJson* v = new CJson;
    if (!v) return NULL;
    TUint8 c = *iP;
    if (c == '{') {
        v->iType = CJson::EObj;
        iP++;
        Ws();
        if (iP < iEnd && *iP == '}') { iP++; return v; }
        for (;;) {
            Ws();
            HBufC8* key = KeyString();
            if (!key) { delete v; return NULL; }
            if (v->iKeys.Append(key) != KErrNone) { delete key; delete v; return NULL; }
            Ws();
            if (iP >= iEnd || *iP != ':') { delete v; return NULL; }
            iP++;
            CJson* item = Value(aDepth + 1);
            if (!item) { delete v; return NULL; }
            if (v->iItems.Append(item) != KErrNone) { delete item; delete v; return NULL; }
            Ws();
            if (iP < iEnd && *iP == ',') { iP++; continue; }
            if (iP < iEnd && *iP == '}') { iP++; return v; }
            delete v;
            return NULL;
        }
    }
    if (c == '[') {
        v->iType = CJson::EArr;
        iP++;
        Ws();
        if (iP < iEnd && *iP == ']') { iP++; return v; }
        for (;;) {
            CJson* item = Value(aDepth + 1);
            if (!item) { delete v; return NULL; }
            if (v->iItems.Append(item) != KErrNone) { delete item; delete v; return NULL; }
            Ws();
            if (iP < iEnd && *iP == ',') { iP++; continue; }
            if (iP < iEnd && *iP == ']') { iP++; return v; }
            delete v;
            return NULL;
        }
    }
    if (c == '"') {
        v->iType = CJson::EStr;
        v->iStr = String();
        if (!v->iStr) { delete v; return NULL; }
        return v;
    }
    if (Lit("true")) { v->iType = CJson::EBool; v->iBool = ETrue; return v; }
    if (Lit("false")) { v->iType = CJson::EBool; v->iBool = EFalse; return v; }
    if (Lit("null")) { v->iType = CJson::ENull; return v; }
    if (c == '-' || (c >= '0' && c <= '9')) {
        TBool neg = EFalse;
        if (c == '-') { neg = ETrue; iP++; }
        TInt64 n = 0;
        TInt digits = 0;
        while (iP < iEnd && *iP >= '0' && *iP <= '9') {
            if (digits < 18) n = n * 10 + (*iP - '0');
            digits++;
            iP++;
        }
        if (digits == 0) { delete v; return NULL; }
        // fraction / exponent: skipped (SL/1 numbers are integers)
        if (iP < iEnd && *iP == '.') {
            iP++;
            while (iP < iEnd && *iP >= '0' && *iP <= '9') iP++;
        }
        if (iP < iEnd && (*iP == 'e' || *iP == 'E')) {
            iP++;
            if (iP < iEnd && (*iP == '+' || *iP == '-')) iP++;
            while (iP < iEnd && *iP >= '0' && *iP <= '9') iP++;
        }
        v->iType = CJson::ENum;
        v->iNum = neg ? -n : n;
        return v;
    }
    delete v;
    return NULL;
}

CJson* CJson::Parse(const TDesC8& aUtf8)
{
    TJsonParser p(aUtf8);
    CJson* v = p.Value(0);
    if (v && !p.AtEnd()) { delete v; v = NULL; }
    return v;
}

CJson::~CJson()
{
    delete iStr;
    iItems.ResetAndDestroy();
    iKeys.ResetAndDestroy();
}

const CJson* CJson::Get(const TDesC8& aKey) const
{
    if (iType != EObj) return NULL;
    for (TInt i = 0; i < iKeys.Count(); i++)
        if (*iKeys[i] == aKey) return iItems[i];
    return NULL;
}

TPtrC CJson::Str(const TDesC8& aKey, const TDesC& aDefault) const
{
    const CJson* v = Get(aKey);
    if (v && v->iType == EStr && v->iStr) return TPtrC(*v->iStr);
    return TPtrC(aDefault);
}

TInt CJson::Int(const TDesC8& aKey, TInt aDefault) const
{
    const CJson* v = Get(aKey);
    if (!v) return aDefault;
    if (v->iType == ENum) return (TInt)v->iNum;
    if (v->iType == EBool) return v->iBool ? 1 : 0;
    if (v->iType == EStr && v->iStr) {
        TLex lex(*v->iStr);
        TInt n = 0;
        if (lex.Val(n) == KErrNone) return n;
    }
    return aDefault;
}

TBool CJson::Bool(const TDesC8& aKey) const
{
    const CJson* v = Get(aKey);
    if (!v) return EFalse;
    switch (v->iType) {
    case EBool: return v->iBool;
    case ENum: return v->iNum != 0;
    case EStr: return v->iStr && v->iStr->Length() > 0;
    case EArr: case EObj: return v->iItems.Count() > 0;
    default: return EFalse;
    }
}

// ================================================================== writer
TJsonW::TJsonW() : iBuf(NULL), iLen(0), iCap(0), iErr(KErrNone), iDepth(0), iAfterKey(EFalse)
{
    iFirst[0] = ETrue;
}

void TJsonW::Close()
{
    User::Free(iBuf);
    iBuf = NULL;
    iLen = iCap = 0;
}

void TJsonW::Reset()
{
    iLen = 0;
    iErr = KErrNone;
    iDepth = 0;
    iFirst[0] = ETrue;
    iAfterKey = EFalse;
}

void TJsonW::Grow(TInt aNeed)
{
    if (iErr != KErrNone) return;
    if (iLen + aNeed <= iCap) return;
    TInt cap = iCap ? iCap : 512;
    while (cap < iLen + aNeed) cap *= 2;
    TUint8* b = (TUint8*)User::ReAlloc(iBuf, cap);
    if (!b) { iErr = KErrNoMemory; return; }
    iBuf = b;
    iCap = cap;
}

void TJsonW::RawByte(TUint8 aByte)
{
    Grow(1);
    if (iErr != KErrNone) return;
    iBuf[iLen++] = aByte;
}

void TJsonW::Raw(const TDesC8& aBytes)
{
    Grow(aBytes.Length());
    if (iErr != KErrNone) return;
    Mem::Copy(iBuf + iLen, aBytes.Ptr(), aBytes.Length());
    iLen += aBytes.Length();
}

void TJsonW::Sep()
{
    if (iAfterKey) { iAfterKey = EFalse; return; }
    if (!iFirst[iDepth]) RawByte(',');
    iFirst[iDepth] = EFalse;
}

void TJsonW::BeginObj()
{
    Sep();
    RawByte('{');
    if (iDepth < 23) iDepth++;
    iFirst[iDepth] = ETrue;
}

void TJsonW::EndObj()
{
    if (iDepth > 0) iDepth--;
    RawByte('}');
}

void TJsonW::BeginArr()
{
    Sep();
    RawByte('[');
    if (iDepth < 23) iDepth++;
    iFirst[iDepth] = ETrue;
}

void TJsonW::EndArr()
{
    if (iDepth > 0) iDepth--;
    RawByte(']');
}

void TJsonW::Key(const TDesC8& aKey)
{
    Sep();
    RawStr8(aKey);
    RawByte(':');
    iAfterKey = ETrue;
}

static void Escape(TJsonW& aW, TUint aChar, TUint8* aTmp, TInt& aN)
{
    (void)aW;
    aN = 0;
    switch (aChar) {
    case '"': aTmp[0] = '\\'; aTmp[1] = '"'; aN = 2; return;
    case '\\': aTmp[0] = '\\'; aTmp[1] = '\\'; aN = 2; return;
    case '\n': aTmp[0] = '\\'; aTmp[1] = 'n'; aN = 2; return;
    case '\r': aTmp[0] = '\\'; aTmp[1] = 'r'; aN = 2; return;
    case '\t': aTmp[0] = '\\'; aTmp[1] = 't'; aN = 2; return;
    default: break;
    }
    if (aChar < 0x20) {
        const char* hex = "0123456789abcdef";
        aTmp[0] = '\\'; aTmp[1] = 'u'; aTmp[2] = '0'; aTmp[3] = '0';
        aTmp[4] = hex[(aChar >> 4) & 15]; aTmp[5] = hex[aChar & 15];
        aN = 6;
        return;
    }
    if (aChar < 0x80) { aTmp[0] = (TUint8)aChar; aN = 1; return; }
    if (aChar < 0x800) {
        aTmp[0] = (TUint8)(0xC0 | (aChar >> 6));
        aTmp[1] = (TUint8)(0x80 | (aChar & 0x3F));
        aN = 2;
        return;
    }
    if (aChar < 0x10000) {
        aTmp[0] = (TUint8)(0xE0 | (aChar >> 12));
        aTmp[1] = (TUint8)(0x80 | ((aChar >> 6) & 0x3F));
        aTmp[2] = (TUint8)(0x80 | (aChar & 0x3F));
        aN = 3;
        return;
    }
    aTmp[0] = (TUint8)(0xF0 | (aChar >> 18));
    aTmp[1] = (TUint8)(0x80 | ((aChar >> 12) & 0x3F));
    aTmp[2] = (TUint8)(0x80 | ((aChar >> 6) & 0x3F));
    aTmp[3] = (TUint8)(0x80 | (aChar & 0x3F));
    aN = 4;
}

void TJsonW::Str(const TDesC& aText)
{
    Sep();
    RawByte('"');
    TUint8 tmp[8];
    TInt n = 0;
    for (TInt i = 0; i < aText.Length(); i++) {
        TUint c = aText[i];
        if (c >= 0xD800 && c < 0xDC00 && i + 1 < aText.Length()) {
            TUint d = aText[i + 1];
            if (d >= 0xDC00 && d < 0xE000) {
                c = 0x10000 + ((c - 0xD800) << 10) + (d - 0xDC00);
                i++;
            }
        }
        Escape(*this, c, tmp, n);
        Raw(TPtrC8(tmp, n));
    }
    RawByte('"');
}

void TJsonW::Str8(const TDesC8& aAscii)
{
    Sep();
    RawStr8(aAscii);
}

void TJsonW::RawStr8(const TDesC8& aAscii)
{
    RawByte('"');
    TUint8 tmp[8];
    TInt n = 0;
    for (TInt i = 0; i < aAscii.Length(); i++) {
        TUint c = aAscii[i];
        if (c >= 0x80) { RawByte((TUint8)c); continue; }   // already UTF-8
        Escape(*this, c, tmp, n);
        Raw(TPtrC8(tmp, n));
    }
    RawByte('"');
}

void TJsonW::Int(TInt64 aValue)
{
    Sep();
    TBuf8<24> b;
    b.Num(aValue);
    Raw(b);
}

void TJsonW::Bool(TBool aValue)
{
    Sep();
    if (aValue) Raw(_L8("true")); else Raw(_L8("false"));
}

void TJsonW::Null()
{
    Sep();
    Raw(_L8("null"));
}
