// Host driver for tests/test_daemon_json.py: runs symbiolinkd's sljson.cpp
// (phone/native/symbiolinkd/src) against shim/e32base.h on a PC.
//   json_driver roundtrip  < lines   parse each line, write it back (or "PARSE-ERROR")
//   json_driver sample               a fixed object built with the writer
#include "sljson.h"
#include <cstdio>
#include <string>
#include <iostream>

static void Dump(TJsonW& w, const CJson& v)
{
    switch (v.Type()) {
    case CJson::ENull: w.Null(); break;
    case CJson::EBool: w.Bool(v.iBool); break;
    case CJson::ENum: w.Int(v.iNum); break;
    case CJson::EStr: w.Str(*v.iStr); break;
    case CJson::EArr:
        w.BeginArr();
        for (TInt i = 0; i < v.iItems.Count(); i++) Dump(w, *v.iItems[i]);
        w.EndArr();
        break;
    case CJson::EObj:
        w.BeginObj();
        for (TInt i = 0; i < v.iItems.Count(); i++) { w.Key(*v.iKeys[i]); Dump(w, *v.iItems[i]); }
        w.EndObj();
        break;
    }
}

static void Print(TJsonW& w)
{
    fwrite(w.Des().Ptr(), 1, w.Des().Length(), stdout);
    printf("\n");
}

int main(int argc, char** argv)
{
    std::string mode = argc > 1 ? argv[1] : "roundtrip";
    if (mode == "sample") {
        static const TUint16 uni[] = {'h', 0xE9, 'l', 0x20AC, '\n', '"', '\\', 0x01, 0xD83D, 0xDE00};
        TJsonW w;
        w.BeginObj();
        w.KBool(_L8("ok"), ETrue);
        w.KInt(_L8("big"), 4294967296LL);
        w.KInt(_L8("neg"), -30477);
        w.KStr(_L8("text"), TPtrC(uni, 10));
        w.Key(_L8("empty_obj")); w.BeginObj(); w.EndObj();
        w.Key(_L8("arr")); w.BeginArr(); w.Str8(_L8("a")); w.Int(1); w.Null();
        w.BeginObj(); w.KStr8(_L8("k"), _L8("v")); w.EndObj(); w.BeginArr(); w.EndArr(); w.EndArr();
        w.Key(_L8("nested")); w.BeginObj(); w.Key(_L8("x")); w.BeginObj(); w.KBool(_L8("f"), EFalse);
        w.EndObj(); w.KStr8(_L8("y"), _L8("C:\\Data")); w.EndObj();
        w.EndObj();
        Print(w);
        w.Close();
        return 0;
    }
    std::string line;
    while (std::getline(std::cin, line)) {
        CJson* v = CJson::Parse(TPtrC8((const TUint8*)line.data(), (TInt)line.size()));
        if (!v) { printf("PARSE-ERROR\n"); continue; }
        TJsonW w;
        Dump(w, *v);
        Print(w);
        // accessor checks on objects: "op" and args.size
        if (v->Type() == CJson::EObj && v->Get(_L8("args"))) {
            const CJson* a = v->Get(_L8("args"));
            printf("#int size=%d quality=%d missing=%d bool_force=%d\n", a->Int(_L8("size"), -1),
                   a->Int(_L8("quality"), -1), a->Int(_L8("nope"), 77), a->Bool(_L8("force")));
        }
        w.Close();
        delete v;
    }
    return 0;
}
