// sljson.h - the small JSON reader and writer symbiolinkd needs for SL/1
// REQ/RES payloads (UTF-8 on the wire, UTF-16 descriptors inside).
#ifndef SLJSON_H
#define SLJSON_H

#include <e32base.h>

// ------------------------------------------------------------------ reader
class CJson : public CBase
{
public:
    enum TType { ENull, EBool, ENum, EStr, EArr, EObj };

    // Parses one JSON value; NULL when the text is not valid JSON.
    static CJson* Parse(const TDesC8& aUtf8);
    ~CJson();

    TType Type() const { return iType; }
    // object member by ASCII key, NULL when absent
    const CJson* Get(const TDesC8& aKey) const;
    TBool Has(const TDesC8& aKey) const { return Get(aKey) != NULL; }
    // member as text (string, or a number printed), aDefault when absent
    TPtrC Str(const TDesC8& aKey, const TDesC& aDefault = KNullDesC) const;
    // member as integer (number, numeric string, bool), aDefault when absent
    TInt Int(const TDesC8& aKey, TInt aDefault = 0) const;
    // member truthiness (Python rules: 0, "", null, false = false)
    TBool Bool(const TDesC8& aKey) const;

    TType iType;
    TBool iBool;
    TInt64 iNum;
    HBufC* iStr;                    // EStr
    RPointerArray<CJson> iItems;    // EArr values / EObj values
    RPointerArray<HBufC8> iKeys;    // EObj keys (UTF-8 bytes)
};

// ------------------------------------------------------------------ writer
// Builds a UTF-8 JSON text in a growing heap buffer. Errors (no memory) are
// sticky: Error() is KErrNoMemory and Des() holds what fitted.
class TJsonW
{
public:
    TJsonW();
    void Close();
    void Reset();

    void BeginObj();
    void EndObj();
    void BeginArr();
    void EndArr();
    void Key(const TDesC8& aKey);       // ASCII key

    void Str(const TDesC& aText);
    void Str8(const TDesC8& aAscii);   // ASCII / already-UTF-8 text
    void Int(TInt64 aValue);
    void Bool(TBool aValue);
    void Null();

    // key + value shorthands
    void KStr(const TDesC8& aKey, const TDesC& aText) { Key(aKey); Str(aText); }
    void KStr8(const TDesC8& aKey, const TDesC8& aText) { Key(aKey); Str8(aText); }
    void KInt(const TDesC8& aKey, TInt64 aValue) { Key(aKey); Int(aValue); }
    void KBool(const TDesC8& aKey, TBool aValue) { Key(aKey); Bool(aValue); }

    TPtrC8 Des() const { return TPtrC8(iBuf, iLen); }
    TInt Error() const { return iErr; }
    TInt Length() const { return iLen; }

private:
    void Sep();
    void Raw(const TDesC8& aBytes);
    void RawStr8(const TDesC8& aAscii);
    void RawByte(TUint8 aByte);
    void Grow(TInt aNeed);

    TUint8* iBuf;
    TInt iLen;
    TInt iCap;
    TInt iErr;
    TInt iDepth;
    TBool iFirst[24];
    TBool iAfterKey;
};

#endif
