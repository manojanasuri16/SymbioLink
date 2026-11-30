// Minimal host (Linux g++) stand-ins for the Symbian types that
// phone/native/symbiolinkd/src/sljson.cpp uses, so tests/test_daemon_json.py
// can run the JSON reader/writer on a PC. Only what sljson.cpp needs, with
// the same semantics; not a general Symbian emulation.
#ifndef HOST_E32BASE_H
#define HOST_E32BASE_H

#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <cstdio>
#include <new>

typedef int TInt;
typedef unsigned int TUint;
typedef int TBool;
typedef long long TInt64;
typedef unsigned char TUint8;
typedef unsigned short TUint16;
typedef unsigned short TText;
const TBool ETrue = 1;
const TBool EFalse = 0;
const TInt KErrNone = 0;
const TInt KErrNoMemory = -4;
const TInt KErrOverflow = -9;

struct TChar {
    TUint c;
    TChar(TUint a) : c(a) {}
    operator TUint() const { return c; }
};

class CBase {
public:
    virtual ~CBase() {}
    static void* operator new(size_t n) { void* p = calloc(1, n); return p; }
    static void operator delete(void* p) { free(p); }
};

namespace User {
inline void* ReAlloc(void* p, TInt n) { return realloc(p, n); }
inline void Free(void* p) { free(p); }
}
namespace Mem {
inline void Copy(void* d, const void* s, TInt n) { memmove(d, s, n); }
}

template <class T> inline T Min(T a, T b) { return a < b ? a : b; }

// ---------------------------------------------------------- 8-bit descs
class TDesC8 {
public:
    TDesC8(const TUint8* p, TInt n) : iP(p), iN(n) {}
    TInt Length() const { return iN; }
    const TUint8* Ptr() const { return iP; }
    TUint8 operator[](TInt i) const { return iP[i]; }
    bool operator==(const TDesC8& o) const { return iN == o.iN && memcmp(iP, o.iP, iN) == 0; }
protected:
    const TUint8* iP;
    TInt iN;
};
typedef TDesC8 TPtrC8;
inline TPtrC8 MkL8(const char* s) { return TPtrC8((const TUint8*)s, strlen(s)); }
#define _L8(s) MkL8(s)
static const TPtrC8 KNullDesC8((const TUint8*)"", 0);

template <int N> class TBuf8 : public TDesC8 {
public:
    TBuf8() : TDesC8(0, 0) { iP = iB; }
    void Num(TInt64 v) { iN = snprintf((char*)iB, N, "%lld", v); }
    TUint8 iB[N];
};

// ---------------------------------------------------------- 16-bit descs
class TDesC {
public:
    TDesC(const TUint16* p, TInt n) : iP(p), iN(n) {}
    TInt Length() const { return iN; }
    const TUint16* Ptr() const { return iP; }
    TUint operator[](TInt i) const { return iP[i]; }
protected:
    const TUint16* iP;
    TInt iN;
};
typedef TDesC TPtrC;
static const TUint16 kEmpty16[1] = {0};
static const TPtrC KNullDesC(kEmpty16, 0);

class TPtr {
public:
    TPtr(TUint16* p, TInt* n, TInt max) : iP(p), iN(n), iMax(max) {}
    TInt Length() const { return *iN; }
    TInt MaxLength() const { return iMax; }
    void Append(TChar c) { if (*iN < iMax) iP[(*iN)++] = (TUint16)c.c; }
    TUint16& operator[](TInt i) { return iP[i]; }
private:
    TUint16* iP; TInt* iN; TInt iMax;
};

class HBufC : public TDesC {
public:
    static HBufC* New(TInt max) {
        void* m = malloc(sizeof(HBufC) + sizeof(TUint16) * (max + 1));
        if (!m) return 0;
        HBufC* h = new (m) HBufC(max);
        return h;
    }
    static void operator delete(void* p) { free(p); }
    TPtr Des() { return TPtr(buf(), &iN, iMax); }
    TDesC& operator*() { return *this; }
private:
    HBufC(TInt max) : TDesC(0, 0), iMax(max) { iP = buf(); }
    TUint16* buf() { return (TUint16*)(this + 1); }
    TInt iMax;
};

class TPtr8 {
public:
    TPtr8(TUint8* p, TInt* n, TInt max) : iP(p), iN(n), iMax(max) {}
    void Copy(const TDesC& s) { *iN = 0; for (TInt i = 0; i < s.Length() && i < iMax; i++) iP[(*iN)++] = (TUint8)s[i]; }
private:
    TUint8* iP; TInt* iN; TInt iMax;
};

class HBufC8 : public TDesC8 {
public:
    static HBufC8* New(TInt max) {
        void* m = malloc(sizeof(HBufC8) + max + 1);
        if (!m) return 0;
        return new (m) HBufC8(max);
    }
    static void operator delete(void* p) { free(p); }
    TPtr8 Des() { return TPtr8(buf(), &iN, iMax); }
private:
    HBufC8(TInt max) : TDesC8(0, 0), iMax(max) { iP = buf(); }
    TUint8* buf() { return (TUint8*)(this + 1); }
    TInt iMax;
};

class TLex {
public:
    TLex(const TDesC& d) : iD(d) {}
    TInt Val(TInt& out) {
        char b[32]; TInt n = 0;
        for (TInt i = 0; i < iD.Length() && n < 31; i++) b[n++] = (char)iD[i];
        b[n] = 0;
        char* end = 0;
        long v = strtol(b, &end, 10);
        if (end == b) return -6;
        out = (TInt)v;
        return KErrNone;
    }
private:
    const TDesC& iD;
};

template <class T> class RPointerArray {
public:
    RPointerArray() : iA(0), iN(0) {}
    TInt Append(T* p) {
        T** a = (T**)realloc(iA, sizeof(T*) * (iN + 1));
        if (!a) return KErrNoMemory;
        iA = a; iA[iN++] = p; return KErrNone;
    }
    TInt Count() const { return iN; }
    T* operator[](TInt i) const { return iA[i]; }
    void ResetAndDestroy() { for (TInt i = 0; i < iN; i++) delete iA[i]; free(iA); iA = 0; iN = 0; }
private:
    T** iA; TInt iN;
};

#endif
