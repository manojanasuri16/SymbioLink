# Minimal JSON for Python 2.2 / PyS60 1.4.5 (no json, no struct, no zlib).
# Output is pure ASCII: non-ASCII characters are escaped as \uXXXX, so the
# result can be sent as bytes without an encoding step.
#
# Supported: dict, list, tuple, str/unicode, int, long, float (decoded as
# float), True, False, None. Enough for the SB/1 control frames.

import types

_ESC = {'"': '\\"', '\\': '\\\\', '\n': '\\n', '\r': '\\r', '\t': '\\t',
        '\b': '\\b', '\f': '\\f'}


def _escape(text):
    out = []
    for i in range(len(text)):
        ch = text[i]
        if _ESC.has_key(ch):
            out.append(_ESC[ch])
        elif ch < ' ' or ch > '~':
            out.append('\\u%04x' % ord(ch))
        else:
            out.append(ch)
    return '"' + ''.join(out) + '"'


def dumps(obj):
    if obj is None:
        return 'null'
    if obj is True:
        return 'true'
    if obj is False:
        return 'false'
    t = type(obj)
    if t is types.IntType or t is types.LongType:
        return str(obj)
    if t is types.FloatType:
        return repr(obj)
    if t is types.UnicodeType or t is types.StringType:
        return _escape(obj)
    if t is types.ListType or t is types.TupleType:
        parts = []
        for item in obj:
            parts.append(dumps(item))
        return '[' + ','.join(parts) + ']'
    if t is types.DictType:
        parts = []
        for key in obj.keys():
            parts.append(_escape(key) + ':' + dumps(obj[key]))
        return '{' + ','.join(parts) + '}'
    # last resort: stringify (keeps a bad value from killing the server)
    return _escape(str(obj))


class JSONError(Exception):
    pass


class _Parser(object):
    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in ' \t\r\n':
            self.i = self.i + 1

    def error(self, what):
        raise JSONError('%s at %d' % (what, self.i))

    def parse(self):
        self.ws()
        value = self.value()
        self.ws()
        if self.i != len(self.s):
            self.error('trailing data')
        return value

    def value(self):
        self.ws()
        if self.i >= len(self.s):
            self.error('unexpected end')
        ch = self.s[self.i]
        if ch == '{':
            return self.obj()
        if ch == '[':
            return self.arr()
        if ch == '"':
            return self.string()
        if self.s.startswith('true', self.i):
            self.i = self.i + 4
            return True
        if self.s.startswith('false', self.i):
            self.i = self.i + 5
            return False
        if self.s.startswith('null', self.i):
            self.i = self.i + 4
            return None
        return self.number()

    def obj(self):
        self.i = self.i + 1
        out = {}
        self.ws()
        if self.i < len(self.s) and self.s[self.i] == '}':
            self.i = self.i + 1
            return out
        while 1:
            self.ws()
            key = self.string()
            self.ws()
            if self.i >= len(self.s) or self.s[self.i] != ':':
                self.error('expected :')
            self.i = self.i + 1
            out[key] = self.value()
            self.ws()
            if self.i >= len(self.s):
                self.error('unexpected end in object')
            ch = self.s[self.i]
            self.i = self.i + 1
            if ch == '}':
                return out
            if ch != ',':
                self.error('expected , or }')

    def arr(self):
        self.i = self.i + 1
        out = []
        self.ws()
        if self.i < len(self.s) and self.s[self.i] == ']':
            self.i = self.i + 1
            return out
        while 1:
            out.append(self.value())
            self.ws()
            if self.i >= len(self.s):
                self.error('unexpected end in array')
            ch = self.s[self.i]
            self.i = self.i + 1
            if ch == ']':
                return out
            if ch != ',':
                self.error('expected , or ]')

    def string(self):
        if self.i >= len(self.s) or self.s[self.i] != '"':
            self.error('expected string')
        self.i = self.i + 1
        out = []
        while 1:
            if self.i >= len(self.s):
                self.error('unterminated string')
            ch = self.s[self.i]
            self.i = self.i + 1
            if ch == '"':
                return ''.join(out)
            if ch != '\\':
                out.append(ch)
                continue
            if self.i >= len(self.s):
                self.error('bad escape')
            esc = self.s[self.i]
            self.i = self.i + 1
            if esc == 'u':
                if self.i + 4 > len(self.s):
                    self.error('short \\u')
                code = int(self.s[self.i:self.i + 4], 16)
                self.i = self.i + 4
                out.append(unichr(code).encode('utf-8', 'replace'))
            elif esc == 'n':
                out.append('\n')
            elif esc == 't':
                out.append('\t')
            elif esc == 'r':
                out.append('\r')
            elif esc == 'b':
                out.append('\b')
            elif esc == 'f':
                out.append('\f')
            else:
                out.append(esc)

    def number(self):
        start = self.i
        if self.i < len(self.s) and self.s[self.i] in '-+':
            self.i = self.i + 1
        while self.i < len(self.s) and self.s[self.i] in '0123456789.eE+-':
            self.i = self.i + 1
        text = self.s[start:self.i]
        if not text:
            self.error('expected value')
        if text.find('.') >= 0 or text.find('e') >= 0 or text.find('E') >= 0:
            return float(text)
        return int(text)


def loads(text):
    if type(text) is types.UnicodeType:
        text = text.encode('utf-8')
    return _Parser(text).parse()
