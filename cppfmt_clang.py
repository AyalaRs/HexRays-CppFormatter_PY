"""Clang-backed syntax checking and stub generation for reformatted pseudocode.

The reformatter prints Hex-Rays pseudocode and rewrites it textually.  This
module closes the loop with ``libclang``:

* :func:`check_function` parses the printed text of one function after adding a
  stub preamble, so the diagnostics that remain are real defects in the
  emitted C++ rather than missing declarations.
* :func:`ast_consistency` parses the text before and after a rewrite and
  compares the names each side reaches, which is the check that the
  transformation kept the code logically the same.
* :class:`StubBuilder` builds the preamble.  Each round parses the source with
  libclang and only adds a stub for a name clang actually reports as unknown.
  When the type library knows the name its printed declaration is normalised
  and used, so struct layouts are real; when the type library has nothing, a
  forward declaration is emitted.

``libclang`` is loaded once, on first use, from the ``clang`` package in the
``ida`` conda environment (``site-packages/clang/native/libclang.dll``).  The
CLI-compatibility check is disabled because that DLL ships with the wheel and
need not match the version string the Python bindings ask for.
"""
import os
import collections
import re
import time
import ida_nalt
import ida_idaapi
import ida_name
import idc
import ida_typeinf
import idautils

#: Flags for the C++ parse.  ``-fms-extensions`` because Hex-Rays emits
#: Microsoft types and annotations; ``-ferror-limit=0`` so one pass reports
#: every defect instead of stopping after twenty.
PARSE_ARGS = ["-x", "c++", "-std=c++17", "-fms-extensions",
              "-ferror-limit=0"]

_CI = None
_INDEX = None


BASE = [
    "typedef decltype(sizeof(0)) size_t;",
    "typedef unsigned char _BYTE;",
    "typedef unsigned short _WORD;",
    "typedef unsigned int _DWORD;",
    "typedef unsigned long long _QWORD;",
    "typedef unsigned char _BOOL1;",
    "typedef unsigned short _BOOL2;",
    "typedef unsigned int _BOOL4;",
    "typedef unsigned long long _BOOL8;",
    "typedef unsigned char _BYTE;",
    "struct __stub_val {",
    "  template <class T> operator T() const;",
    "  template <class T> __stub_val &operator=(const T &);",
    "  __stub_val &operator=(const __stub_val &);",
    "  template <class T> __stub_val &operator[](const T &);",
    "  template <class T> bool operator==(const T &) const;",
    "  template <class T> bool operator!=(const T &) const;",
    "  template <class T> bool operator<(const T &) const;",
    "  template <class T> bool operator>(const T &) const;",
    "  template <class T> bool operator<=(const T &) const;",
    "  template <class T> bool operator>=(const T &) const;",
    "  template <class T> __stub_val operator+(const T &) const;",
    "  template <class T> __stub_val operator-(const T &) const;",
    "  template <class T> __stub_val operator*(const T &) const;",
    "  template <class T> __stub_val operator/(const T &) const;",
    "  template <class T> __stub_val operator%(const T &) const;",
    "  template <class T> __stub_val operator|(const T &) const;",
    "  template <class T> __stub_val operator&(const T &) const;",
    "  template <class T> __stub_val operator^(const T &) const;",
    "  template <class T> __stub_val operator<<(const T &) const;",
    "  template <class T> __stub_val operator>>(const T &) const;",
    "  __stub_val operator-() const;",
    "  __stub_val operator!() const;",
    "  __stub_val operator~() const;",
    "  __stub_val &operator++();",
    "  __stub_val &operator--();",
    "  __stub_val operator++(int);",
    "  __stub_val operator--(int);",
    "  template <class T> __stub_val &operator+=(const T &);",
    "  template <class T> __stub_val &operator-=(const T &);",
    "  template <class T> __stub_val &operator*=(const T &);",
    "  template <class T> __stub_val &operator/=(const T &);",
    "  template <class T> __stub_val &operator%=(const T &);",
    "  template <class T> __stub_val &operator&=(const T &);",
    "  template <class T> __stub_val &operator|=(const T &);",
    "  template <class T> __stub_val &operator^=(const T &);",
    "  template <class T> __stub_val &operator<<=(const T &);",
    "  template <class T> __stub_val &operator>>=(const T &);",
    "  __stub_val operator*() const;",
    "  __stub_val *operator->();",
    "  template <class T> T *operator->() const;",
    "  template <class... A> __stub_val operator()(A ...) const;",
    "};",
    "template <class T> struct __stub_rb { typedef bool type; };",
    "template <class T> struct __stub_rv { typedef __stub_val type; };",
    "template <> struct __stub_rb<__stub_val> {};",
    "template <> struct __stub_rv<__stub_val> {};",
    "template <class T> typename __stub_rb<T>::type operator==(const T &, const __stub_val &);",
    "template <class T> typename __stub_rb<T>::type operator!=(const T &, const __stub_val &);",
    "template <class T> typename __stub_rb<T>::type operator<(const T &, const __stub_val &);",
    "template <class T> typename __stub_rb<T>::type operator>(const T &, const __stub_val &);",
    "template <class T> typename __stub_rb<T>::type operator<=(const T &, const __stub_val &);",
    "template <class T> typename __stub_rb<T>::type operator>=(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator+(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator-(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator*(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator/(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator%(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator&(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator|(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator^(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator<<(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator>>(const T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator+=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator-=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator*=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator/=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator%=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator&=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator|=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator^=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator<<=(T &, const __stub_val &);",
    "template <class T> typename __stub_rv<T>::type operator>>=(T &, const __stub_val &);",
    "template <class... A> __stub_val __stub_fn(A ...);",
    "template <class... A> void *operator new(size_t, A ...);",
    "template <class... A> void *operator new[](size_t, A ...);",
    "#define LOBYTE(x) (*(unsigned char *)&(x))",
    "#define HIBYTE(x) (*((unsigned char *)&(x) + 1))",
    "#define BYTE1(x) (*(unsigned char *)&(x))",
    "#define BYTE2(x) (*((unsigned char *)&(x) + 1))",
    "#define LOWORD(x) (*(unsigned short *)&(x))",
    "#define HIWORD(x) (*((unsigned short *)&(x) + 1))",
    "#define __stdcall",
    "#define __fastcall",
    "#define __thiscall",
    "#define __cdecl",
    "#define __usercall",
    "#define __cppobj",
    "#define __declspec(x)",
    "#define __fixed(x)",
    "#define __at(x)",
    "#define __offset(...)",
    "#define __spoils(x)",
    "#define __shifted(type, n)",
    "#define ADJ(x) (x)",
    "#define SHIWORD(x) ((unsigned short)((x) >> 16))",
    "#define SLOWORD(x) ((short)(x))",
    "#define SLOBYTE(x) ((char)(x))",
    "#define SBYTE1(x) (*(char *)&(x))",
    "#define SBYTE2(x) (*((char *)&(x) + 1))",
]

IDENT = re.compile(r"\b[A-Za-z_]\w*\b")
_BRACE = re.compile(r"^(.*?)(\{.*\})\s*(\w*)$", re.S)
_TYPE_TAIL = re.compile(r"^(.*?)(\**)\s*(\w+)$", re.S)
_FWD_ONLY = re.compile(r"^(struct|union|enum)\s+(\w+)$")
_ALIAS = re.compile(r"^typedef\s+(\w+)\s+(\w+);$")
_TAGDEF = re.compile(r"^(struct|union|enum)\s+(\w+)")
_FNPTR_ALIAS = re.compile(
    r"^(?P<head>.*?\(\s*(?:__\w+\s+)?\*\s*)(?P<name>\w+)(?P<tail>\s*\)\s*\(.*\))$", re.S)
_ENUM_TAG_ALIAS = re.compile(r"^enum\s+(\w+)\s+(\w+)$")

#: Spans that must not be scanned for identifiers or braces: literals and
#: comments.  Hex-Rays prints both, and a brace or a name inside one is text.
_SCAN_TOKEN = re.compile(
    r'"(?:[^"\\\n]|\\.)*"'                # string literal
    r"|'(?:[^'\\\n]|\\.)*'"                  # character literal
    r"|//[^\n]*"                              # line comment
    r"|/\*.*?\*/", re.S)                      # block comment

_BUILTIN = set((
    "void char short int long float double signed unsigned bool wchar_t "
    "__int8 __int16 __int32 __int64 _BYTE _WORD _DWORD _QWORD size_t"
).split())

_MISSING = [
    re.compile(r"^unknown type name '(\w+)'"),
    re.compile(r"^use of undeclared identifier '(\w+)'"),
    re.compile(r"^member access into incomplete type '(?:struct |union |enum )?(\w+)'"),
    re.compile(r"^variable has incomplete type '(?:struct |union |enum )?(\w+)'"),
    re.compile(r"^field has incomplete type '(?:struct |union |enum )?(\w+)'"),
    re.compile(r"^incomplete result type '(\w+)' in function definition"),
    re.compile(r"^no type named '(\w+)' in '(\w+)'"),
    re.compile(r"^no member named '(\w+)' in '(\w+)'"),
    re.compile(r"^no matching function for call to '(\w+)'"),
    re.compile(r"^call to undeclared function '(\w+)'"),
    re.compile(r"^call to function '(\w+)' that is neither"),
    re.compile(r"^'(\w+)' is not a class, namespace, or enumeration"),
    re.compile(r"^redefinition of '(\w+)'"),
    re.compile(r"^redefinition of '(\w+)'"),
]

# A ``new T(...)``, or a by-value ``T``, whose stubbed class declares no
# constructor: the class needs one that accepts any argument list, so the
# declaration added is a variadic template constructor.  The diagnostic names
# the class, so it can be satisfied from the message alone.
_MISSING_CTOR = re.compile(
    r"^no matching constructor for initialization of '(?:class |struct )?(\w+)'")

# A Hex-Rays local whose declared type is an enum may be assigned a plain
# ``int`` field: the decompiler prints the enum for the variable while the
# structure field itself is typed ``int`` in the type library.  C++ rejects
# that conversion, so the enum stub is replaced by an integer typedef and the
# enumerators become integer constants.  The message names the enum.
_ENUM_INT_MIX = re.compile(
    r"^(?:assigning to|cannot initialize a variable of type|"
    r"cannot initialize return object of type) '(\w+)' "
    r"(?:from incompatible type|with an lvalue of type) 'int'$")

# An out-of-line ctor/dtor definition whose class declares none: clang
# synthesised one implicitly and defining it again is the error, so the class
# needs an explicit declaration of the shape the definition has.  The message
# carries no class name, so the definition itself is read from the parsed unit.
_IMPLICIT_DTOR = re.compile(r"^definition of implicitly declared destructor$")
_IMPLICIT_CTOR = re.compile(
    r"^definition of implicitly declared default constructor$")

# An out-of-line member definition the stubbed class does not declare.  It is
# not part of _MISSING because the stub cannot be built from the name alone:
# the class needs a member function declaration matching the definition's
# signature, which is read from the parsed unit.
_OUT_OF_LINE = re.compile(
    r"^out-of-line definition of '(\w+)' does not match any declaration in '(\w+)'")


def _til_decl(til, name):
    """The type library's printed declaration for `name`, or None."""
    try:
        if not ida_typeinf.get_named_type_tid(name):
            return None
        r = ida_typeinf.get_named_type(til, name, ida_typeinf.NTF_TYPE)
        if not r:
            return None
        tstr, fstr = r[1], r[2]
        return ida_typeinf.idc_print_type(tstr, fstr or b"", name, 0)
    except Exception:
        return None


#: Enumerator name -> the enum types whose printed body defines it, in names
#: order.  ``get_named_type_tid`` resolves an enumerator name, yet
#: ``get_named_type`` with ``NTF_TYPE`` prints no declaration for one, so an
#: enumerator met in expression position cannot be declared on its own: the
#: enum that owns it is declared instead, which keeps the name a genuine
#: constant expression as in the original source.
_ENUM_MEMBERS = None


def _enum_members():
    """Map each type library enumerator name to the enums defining it."""
    global _ENUM_MEMBERS
    if _ENUM_MEMBERS is not None:
        return _ENUM_MEMBERS
    table = {}
    try:
        til = ida_typeinf.get_idati()
        for tname in til.get_type_names() or []:
            tif = til.get_named_type(tname)
            if not tif or not tif.is_enum():
                continue
            ed = ida_typeinf.enum_type_data_t()
            if not tif.get_enum_details(ed):
                continue
            for i in range(len(ed)):
                table.setdefault(ed[i].name, []).append(tname)
    except Exception:
        table = {}
    for owners in table.values():
        owners.sort()
    _ENUM_MEMBERS = table
    return table


#: A demangled symbol's base type, when it is entirely made of the arithmetic
#: keywords.  The qualified name in the printed code (`CmdBar::rgtbitemNew`) is
#: what the type library is looked up by, and it holds only the mangled symbol,
#: so a qualified spelling has to be matched against the demangled names once.
_QUALS = None
_SCALAR_WORDS = set((
    "int", "unsigned", "signed", "short", "long", "char", "bool",
    "__int8", "__int16", "__int32", "__int64", "void"))
_QU_SYM = re.compile(r"([A-Za-z_]\w*::[A-Za-z_]\w*)$")
_AN_ACCESS = re.compile(r"^(private|protected|public):\s*")


def _qualified_types():
    """Map each ``Class::member`` spelling to its demangled base type.

    Only symbols the database stores under their mangled name have a
    qualified spelling in the printed pseudocode, and only a value of
    arithmetic type can be spliced into a stub struct without making every
    access on it a new diagnostic, so only those are returned.
    """
    global _QUALS
    if _QUALS is not None:
        return _QUALS
    table = {}
    try:
        for _ea, mangled in idautils.Names():
            if not mangled.startswith("?"):
                continue
            dem = ida_name.demangle_name(mangled, 0)
            if not dem or "(" in dem:
                continue
            m = _QU_SYM.search(dem)
            if not m:
                continue
            base = dem[:m.start()].strip()
            base = _AN_ACCESS.sub("", base).strip()
            words = IDENT.findall(base)
            if not words or not all(w in _SCALAR_WORDS for w in words):
                continue
            if re.search(r"[*&\[\]()]", base):
                continue
            table[m.group(1)] = base
    except Exception:
        table = {}
    _QUALS = table
    return _QUALS


def _strip_attr(text, name):
    """Remove every ``name(...)``, matching the parentheses.

    A plain ``[^)]*`` stops at the first closing parenthesis and would cut
    ``__declspec(align(4))`` in half, leaving the stray ``)`` that made a
    struct stub read ``struct) CLIP {...}``.
    """
    out = []
    key = name + "("
    i = 0
    while True:
        j = text.find(key, i)
        if j < 0:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:j])
        k = j + len(key)
        depth = 1
        while k < len(text) and depth:
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
            k += 1
        i = k


def _normalize(text):
    s = (text or "").strip()
    s = re.sub(r"\s*__tabform\([^)]*\)", "", s)
    s = re.sub(r"\s*__hidden\b", "", s)
    s = _strip_attr(s, "__declspec")
    s = re.sub(r"\s*__fixed\([^)]*\)", "", s)
    s = re.sub(r"\s*__at\([^)]*\)", "", s)
    s = re.sub(r"\s*__offset\([^)]*\)", "", s)
    # The same attributes also print in their short forms: a bare ``__off``
    # or ``__udec`` suffix on a member, and an ``__enum(NAME)`` suffix naming
    # the enum a field's underlying type came from.  None of them is C++,
    # and left in place each one ends a member declaration early, which is
    # what made 52 members read as "expected ';' at end of declaration
    # list".
    s = re.sub(r"\s*__(?:off|udec)\b(?!\s*\()", "", s)
    s = re.sub(r"\s*__enum\([^)]*\)", "", s)
    s = s.replace("__cppobj", " ")
    # IDA prints ``#<number>`` where the type library names no type for a
    # member.  The hash token is not C++ and ends the member declaration
    # early, so give the member the shared value stub as its type instead.
    s = re.sub(r"#\d+\b", "__stub_val", s)
    # IDA prints vtable methods with a parameter literally named 'this',
    # which is a keyword in C++.  Rename it; the signature is unchanged.
    s = re.sub(r"\bthis\b", "this_", s)
    # IDA register-based calling conventions and per-argument register
    # placements (`doubleToLL@<edx:eax>`, `a1@<st0>`) are not C++; drop
    # them so the declaration reads as a plain function prototype.
    s = re.sub(r"\s*__usercall\b|\s*__userpurge\b", "", s)
    s = re.sub(r"@<[^>]*>", "", s)
    # ``__spoils<ecx>`` lists the registers a call clobbers; it is an IDA
    # annotation, not C++.
    s = re.sub(r"\s*__spoils\b\s*<[^>]*>", "", s)
    # IDA qualifies a struct tag that it declared inside another struct
    # (``const struct CMsoComponentVtbl::_MSOCHOSTINFO *``).  The nested name
    # is not a C++ member here, so drop the owner and keep the plain
    # elaborated type, which C++ forward declares on sight.
    s = re.sub(r"\b(struct|union|enum)\s+\w+::", r"\1 ", s)
    return re.sub(r"\s+", " ", s).strip()



def value_deps(decl, name, decls):
    """Names a declaration needs *complete* (not merely declared) before it.

    A struct field or a by-value parameter of type ``T`` requires the full
    definition of ``T``; a ``T *`` only needs ``T`` to be declared, which the
    forward declarations already provide.  Ordering on the by-value names
    alone keeps a heavily self-referential vtable graph from dragging a
    dependency behind its user, which is what happened when every identifier
    counted.
    """
    out = set()
    for mm in re.finditer(r"[()*]|\b([A-Za-z_]\w*)\b", decl):
        tok = mm.group(0)
        if tok in "()*":
            continue
        other = mm.group(1)
        if other == name or other not in decls:
            continue
        if not _fwdable(decls[other]):
            # A typedef or an enum has no forward declaration to fall back on,
            # so it is needed complete wherever it is spelled.
            out.add(other)
            continue
        j = mm.end()
        while j < len(decl) and decl[j] == " ":
            j += 1
        nxt = decl[j] if j < len(decl) else ""
        prev = decl[mm.start() - 1] if mm.start() else ""
        if nxt == "*" or prev == "*":
            continue          # only needs the forward declaration
        out.add(other)
    return out


def _fwdable(decl):
    """Whether a stub declaration can be forward declared on its own."""
    body = decl.split(" ")
    return len(body) > 1 and body[0] in ("struct", "union") and "{" in decl


def _is_type_name(name, decls):
    """Whether `decls` declares `name` as a type (tag, typedef or class)."""
    d = decls.get(name)
    if not d:
        return False
    return d.startswith(("struct ", "union ", "enum ", "class ", "typedef "))


def _elab_alias(name, decls):
    """The tag spelling that replaces ``struct NAME`` for a typedef NAME.

    The type library prints some of its own records through typedef names
    (``struct CTL *``), which C++ rejects: an elaborated specifier cannot
    name a typedef.  Following the alias to the struct tag it stands for
    keeps the elaborated spelling valid.  A pointer typedef has no tag of
    its own, so its bare name is the replacement.
    """
    d = (decls.get(name) or "").strip()
    if not d.startswith("typedef"):
        return None
    m = re.match(r"typedef\s+(struct|union|enum)\s+(\w+)\s*(\*?)\s*(\w+);$", d)
    if m and m.group(4) == name:
        if m.group(3):
            return name
        return "%s %s" % (m.group(1), m.group(2))
    m = re.match(r"typedef\s+(\w+)\s+(\w+);$", d)
    if m and m.group(2) == name:
        src = m.group(1)
        sd = decls.get(src, "")
        t = _TAGDEF.match(sd)
        if t and "{" in sd and t.group(2) == src:
            return "%s %s" % (t.group(1), src)
        return name
    return None


def _fix_elaboration(text, decls):
    """Spell ``struct NAME`` as the tag NAME's typedef actually stands for."""
    def sub(m):
        rep = _elab_alias(m.group(2), decls)
        if not rep or rep == m.group(2):
            return m.group(0)
        return rep
    return re.sub(r"\b(struct|union)\s+(\w+)\b", sub, text)


def _qualify_shadowed(text, decls):
    """Qualify a type name a member of the same name hides in its class.

    A member called like its own type (``HHOOK HHOOK;``) hides that name
    for the rest of the class body, so a later member written ``HHOOK f;``
    reads as an unknown type.  Spelling the later uses ``::HHOOK`` reaches
    the name at file scope and leaves the member's own name alone.
    """
    i = text.find("{")
    if i < 0:
        return text
    head, body = text[:i + 1], text[i + 1:]
    toks = [(m.start(), m.end(), m.group(0)) for m in IDENT.finditer(body)]
    guard = {}
    depth_p = depth_b = 0
    prev_e = 0
    for k, (s, e, t) in enumerate(toks):
        seg = body[prev_e:s]
        depth_p += seg.count("(") - seg.count(")")
        depth_b += seg.count("{") - seg.count("}")
        prev_e = e
        # Only class scope counts, and only outside a parameter list: an
        # unnamed parameter of type T inside a vtable member's signature
        # does not hide anything.
        if depth_p or depth_b:
            continue
        if not _is_type_name(t, decls):
            continue
        # A member hides a type name only when the token really is that
        # member's own declarator name, so the token before it (past any
        # array or pointer stars) must itself be a known type name.
        j = k - 1
        while j >= 0 and toks[j][2] in ("*", "&"):
            j -= 1
        if j < 0:
            continue
        pt = toks[j][2]
        if pt in ("struct", "union", "enum", "typedef"):
            continue
        if not _is_type_name(pt, decls):
            continue
        if body[e:e + 1] not in (";", "[", ",", "="):
            continue
        guard[t] = max(guard.get(t, 0), e)
    if not guard:
        return text
    out = []
    pos = 0
    for k, (s, e, t) in enumerate(toks):
        if t not in guard or s < guard[t]:
            continue
        pre = body[:s].rstrip()
        if pre.endswith(("::", ".", "->")):
            continue
        if re.search(r"\b(?:struct|union|enum|typedef)$", pre):
            continue
        out.append(body[pos:s])
        out.append("::" + t)
        pos = e
    out.append(body[pos:])
    return head + "".join(out)


def _enum_base(rest, body):
    """The `` : <type>`` clause to keep on an enum, or ``""``.

    A TIL enum may fix a signed 32-bit underlying type while holding values
    above ``INT_MAX`` (HRESULTs and other status codes are the common case).
    C++ then rejects every such enumerator as not representable in the
    underlying type, which is one error per enumerator.  Dropping the fixed
    type lets the compiler pick a wide enough underlying type instead, and
    nothing in the generated stubs relies on the enum being 32 bits.
    """
    if not rest.startswith(":"):
        return ""
    for val in re.findall(r"=\s*(0[xX][0-9A-Fa-f]+|\d+)", body):
        if int(val, 0) > 0x7FFFFFFF:
            return ""
    return " " + rest


def _as_declaration(text, name):
    """Turn one printed TIL declaration into C++ for `name`, or None."""
    s = _normalize(text)
    # The type library prints a record type whose whole definition is itself
    # const-qualified (``const struct {...} tagCMD``).  C++ would then make
    # the name a const-qualified record, so a local of that type could be
    # neither default-initialised nor assigned.  The qualifier carries no
    # layout information and the stub only needs the members to resolve, so
    # drop it when a struct/union/enum follows.
    s = re.sub(r"^(?:const|volatile)\s+(?=(?:struct|union|enum)\b)", "", s)
    if not s:
        return None
    m = _FWD_ONLY.match(s)
    if m:
        kw, tag = m.group(1), m.group(2)
        if tag == name:
            return "%s %s;" % (kw, name)
        return "%s %s; typedef %s %s %s;" % (kw, tag, kw, tag, name)
    if s.startswith("enum"):
        m = _BRACE.match(s)
        if not m:
            # ``enum tagX NAME`` names an enum the type library keeps under
            # another tag; forward declare the tag so the elaborated use
            # resolves and mint the alias.  _link() then fetches the tag's
            # real enumerators.
            m2 = _ENUM_TAG_ALIAS.match(s)
            if m2 and m2.group(1) != name:
                tag = m2.group(1)
                return "enum %s; typedef enum %s %s;" % (tag, tag, name)
            return None
        head, body, tail = m.group(1), m.group(2), m.group(3)
        tgt = tail or name
        rest = re.sub(r"^enum\s*", "", head).strip()
        base = _enum_base(rest, body)
        out = "enum %s%s %s" % (tgt, base, body)
        if tail != name:
            out += "; typedef enum %s %s" % (tgt, name)
        return out + ";"
    if s.startswith(("struct", "union")):
        m = _BRACE.match(s)
        if m:
            head, body, tail = m.group(1), m.group(2), m.group(3)
            kw = head.split()[0]
            rest = head[len(kw):].strip()
            tgt = tail or name
            if rest.startswith(":"):
                # a base-class clause needs a complete class; the vtable
                # fields are what the caller actually reads.
                rest = ""
            out = "%s %s%s %s" % (kw, tgt, (" " + rest) if rest else "", body)
            if tail != name:
                out += "; typedef %s %s %s" % (kw, tgt, name)
            return out + ";"
        # no body: "struct tagRECT RECT" or "struct _X *Y"
        m = _TYPE_TAIL.match(s)
        if m and m.group(3) == name:
            kw = s.split()[0]
            pre = m.group(1).strip()
            tag = pre.split()[-1] if pre.split() else name
            stars = m.group(2) or ""
            if tag != kw:
                return "%s %s; typedef %s %s %s%s;" % (
                    kw, tag, kw, tag, stars, name)
    m = _ALIAS.match(s)
    if m and m.group(2) == name:
        return s
    m = _TYPE_TAIL.match(s)
    if m and m.group(3) == name and m.group(1).strip():
        return "typedef %s %s%s;" % (m.group(1).strip(), m.group(2), name)
    # A function-pointer typedef: RET (__cc *NAME)(ARGS).  Neither of the
    # tail patterns above can see NAME, because the argument list follows
    # it, so the type library's own spelling is copied into a typedef.  The
    # call-convention token is valid inside a typedef for clang, so only the
    # missing ``typedef ... ;`` wrapper needs adding.
    m = _FNPTR_ALIAS.match(s)
    if m and m.group("name") == name:
        return "typedef %s%s%s;" % (m.group("head"), name, m.group("tail"))
    return None



_QUALIFIED_DEF = re.compile(
    r"^[^\n{}();=,]*\b(?P<owner>\w+)\s*::\s*(?P<name>\w+)\s*\(", re.M)


def _paren_end(text, i):
    """Index of the ``)`` closing the ``(`` at ``i``, or -1."""
    depth = 0
    while i < len(text):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _mask_literals(text):
    """The same text with literals and comments blanked to spaces."""
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))
    return _SCAN_TOKEN.sub(blank, text)


def _rename_code_ident(text, old, new):
    """Rename the identifier ``old`` to ``new``, skipping literals/comments."""
    out = []
    pos = 0
    rx = re.compile(r"\b%s\b" % old)
    for m in _SCAN_TOKEN.finditer(text):
        out.append(rx.sub(new, text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(rx.sub(new, text[pos:]))
    return "".join(out)


def _brace_end(text, k):
    """Index just past the brace matching the ``{`` at ``k``, or -1."""
    mask = _mask_literals(text)
    depth = 0
    i = k
    while i < len(mask):
        c = mask[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _legalize_this_param(text):
    """Give the printed object pointer of a member definition a legal name.

    Hex-Rays prints a member function's object pointer as an explicit first
    parameter named ``this``, which C++ reserves, so clang rejects the
    parameter name.  Inside that definition a bare ``this`` names the same
    parameter, so the parameter list and the body occurrences have to be
    renamed together: renaming only the parameter would leave the body bound
    to the implicit object pointer, which is an rvalue of a different type
    from the parameter, so every read, address-taken and assignment through
    it would be reported against the wrong object.  Only an out-of-line
    definition whose closing parenthesis is followed by the body's opening
    brace is rewritten, so a qualified call that happens to start a line is
    never taken for a definition.
    """
    out = text
    pos = 0
    while True:
        m = _QUALIFIED_DEF.search(out, pos)
        if not m:
            return out
        i = m.end() - 1                       # the opening parenthesis
        j = _paren_end(out, i)
        if j < 0:
            return out
        bm = re.match(r"\s*(?:const\s*)?\{", out[j + 1:])
        if not bm:
            pos = j + 1
            continue
        params = out[i + 1:j]
        if not re.search(r"\bthis\b", params):
            pos = j + 1
            continue
        fresh = "this_"
        while re.search(r"\b%s\b" % fresh, out):
            fresh += "_"
        grave = j + bm.end()                  # index of the opening brace
        end = _brace_end(out, grave)
        if end < 0:
            end = len(out)
        head = (out[:i + 1] + re.sub(r"\bthis\b", fresh, params)
                + out[j:grave])
        body = _rename_code_ident(out[grave:end], "this", fresh)
        out = head + body + out[end:]
        pos = len(head) + len(body)


def _decl_text(cur, name):
    """The in-class declaration matching the out-of-line definition `cur`.

    A constructor has no return type in C++ and a destructor has neither a
    return type nor parameters, so neither can be spelled from
    ``result_type``: clang reports ``void`` for a constructor and rejects any
    return type on either.  The name is the one the definition spells, which
    for a destructor already carries its ``~``.
    """
    kind = cur.kind.name
    if kind == "DESTRUCTOR":
        return "%s();" % name
    args = ", ".join(a.type.spelling for a in cur.get_arguments())
    if kind == "CONSTRUCTOR":
        return "%s(%s);" % (name, args)
    return "%s %s(%s);" % (cur.result_type.spelling, name, args)


def _method_decl(tu, owner, name):
    """A type-only member declaration for ``owner::name``, or None.

    libclang keeps an out-of-line definition as a cursor whose type is the
    signature with the parameter names already stripped, which is exactly
    what a declaration matching that definition needs.  A plain method is a
    ``CXX_METHOD``; a constructor is a ``CONSTRUCTOR`` and a destructor a
    ``DESTRUCTOR``, and both need a different spelling (see `_decl_text`).
    """
    try:
        for cur in tu.cursor.get_children():
            if cur.spelling != name or not cur.is_definition():
                continue
            if cur.kind.name not in ("CXX_METHOD", "CONSTRUCTOR",
                                     "DESTRUCTOR"):
                continue
            par = cur.semantic_parent
            if par is None or par.spelling != owner:
                continue
            return _decl_text(cur, name)
    except Exception:
        return None
    return None


def _implicit_decl(tu, kind):
    """``(owner, member, declaration)`` for the first out-of-line `kind`.

    "Definition of implicitly declared destructor" names neither the class nor
    the member: clang reports it against a definition whose class declared
    nothing of that name.  The definition is still in the tree, so the owner
    and the spelling are read from its cursor.  Only a definition whose
    semantic parent is a class is usable, since only a class can declare the
    member.
    """
    try:
        for cur in tu.cursor.get_children():
            if cur.kind.name != kind or not cur.is_definition():
                continue
            par = cur.semantic_parent
            if par is None or not par.spelling:
                continue
            name = cur.spelling
            if not name:
                continue
            return par.spelling, name, _decl_text(cur, name)
    except Exception:
        return None
    return None

class StubBuilder(object):
    def __init__(self):
        self.til = ida_typeinf.get_idati()
        self.decls = {}
        self.members = {}
        self.funcmembers = {}
        # members clang reported missing on an object whose type is still a
        # value stub: they belong to ``struct __stub_val``, which every value
        # stub is declared as, so they are spliced into its body.
        self.valmembers = set()
        # a data member spliced into a stubbed class keeps the type the symbol
        # table gives it when that type is a plain arithmetic one; a pointer
        # or class member would make the access a diagnostic instead.
        self.member_types = {}

    # -- what to emit for a name ------------------------------------------
    def _symbol_decl(self, name):
        """A symbol's own type, which the named-type table does not hold."""
        try:
            ea = ida_name.get_name_ea(ida_idaapi.BADADDR, name)
            if ea == ida_idaapi.BADADDR:
                return None
            tif = ida_typeinf.tinfo_t()
            if not ida_nalt.get_tinfo(tif, ea):
                return None
            s = ida_typeinf.print_tinfo("", 0, 0, 0, tif, name, "")
        except Exception:
            return None
        if not s:
            return None
        d = _normalize(s).strip() + ";"
        # an array whose bound the type library does not know cannot be
        # defined here; an extern declaration is all the code needs.
        if re.search(r"\[\s*\]\s*;", d):
            d = "extern " + d
        return d

    def _from_til(self, name):
        d = _til_decl(self.til, name)
        if d:
            return _as_declaration(d, name)
        return self._symbol_decl(name)

    def _link(self, decl, name):
        """Complete the type that `decl` for `name` only names."""
        m = _ALIAS.match(decl)
        if m and m.group(2) == name:
            src = m.group(1)
            if src in _BUILTIN or src in self.decls:
                return
            body = self._from_til(src)
            if body and ("{" in body or _ALIAS.match(body)):
                self.decls[src] = body
            return
        # "struct TAG;" left TAG without a body: fetch the real one
        m = re.match(r"^(?:struct|union|enum)\s+(\w+);", decl)
        if m:
            tag = m.group(1)
            cur = self.decls.get(tag)
            if cur is None or "{" not in cur:
                body = self._from_til(tag)
                if body and "{" in body:
                    self.decls[tag] = body

    def add_type(self, name):
        if name in self.decls:
            return False
        decl = self._from_til(name) or ("struct %s;" % name)
        self.decls[name] = decl
        self._link(decl, name)
        return True

    def drop_global(self, name):
        """Drop a plain variable stub that collides with a later definition."""
        d = self.decls.get(name)
        if d and "{" not in d and "typedef" not in d:
            del self.decls[name]
            return True
        return False

    def relax_enum_to_int(self, name, body=""):
        """Declare enum `name` as an integer alias plus named constants.

        Hex-Rays may title a local with an enum type while the value it
        receives comes from a structure field the type library types ``int``.
        C++ rejects that conversion.  Typing the enum as an integer alias and
        each enumerator as a matching constant keeps every name usable (a
        ``case`` label still resolves) while allowing plain integer operands.
        Returns True when the declaration was rewritten.
        """
        decl = self.decls.get(name)
        if not decl or not decl.startswith("enum"):
            return False
        i, j = decl.find("{"), decl.rfind("}")
        if i < 0 or j < i or name not in IDENT.findall(decl[:i]):
            return False
        # an elaborated ``enum NAME`` specifier needs a real enum tag, which
        # an integer alias cannot provide
        elab = re.compile(r"\benum\s+%s\b" % re.escape(name))
        if elab.search(body):
            return False
        for other, text in self.decls.items():
            if other != name and elab.search(text):
                return False
        pairs = []
        for item in decl[i + 1:j].split(","):
            item = item.strip()
            if not item:
                continue
            mm = re.match(r"^(\w+)\s*(?:=\s*(.+))?$", item, re.S)
            if not mm:
                return False
            pairs.append((mm.group(1), (mm.group(2) or "").strip()))
        if not pairs:
            return False
        width_hi = -1
        width_lo = 0
        for _en, val in pairs:
            if not val:
                continue
            try:
                v = int(val, 0)
            except ValueError:
                continue
            width_hi = max(width_hi, v)
            width_lo = min(width_lo, v)
        if width_hi > 0x7FFFFFFFFFFFFFFF or width_lo < -0x8000000000000000:
            return False
        if width_hi > 0x7FFFFFFF or width_lo < -0x80000000:
            itype = "long long"
        else:
            itype = "int"
        self.decls[name] = "typedef %s %s;" % (itype, name)
        nxt = 0
        for en, val in pairs:
            text = val or str(nxt)
            try:
                nxt = int(text, 0) + 1
            except ValueError:
                nxt += 1
            self.decls[en] = "static const %s %s = %s;" % (itype, en, text)
        return True

    def _enum_owner(self, name):
        """The enum to declare so `name` is a real enumerator constant.

        An enumerator is not a type of its own, so the type library prints no
        declaration for it; the enum that holds it is what makes the name a
        constant expression (`case PIT_3_Form_MDIForm:` and the like).  An
        enum already declared with this name in its body is reused, so two
        names from one enum never declare it twice.
        """
        owners = _enum_members().get(name)
        if not owners:
            return None
        for owner in owners:
            cur = self.decls.get(owner)
            if cur and "{" in cur and name in IDENT.findall(cur):
                return owner
        for owner in owners:
            if owner in self.decls:
                continue
            decl = self._from_til(owner)
            if decl and name in IDENT.findall(decl):
                self.decls[owner] = decl
                self._link(decl, owner)
                return owner
        return None
    def add_value(self, name):
        """A name first seen in expression position may still be a type."""
        if name in self.decls:
            return False
        decl = self._from_til(name)
        if decl:
            self.decls[name] = decl
            self._link(decl, name)
        elif self._enum_owner(name) is None:
            self.decls[name] = "__stub_val %s;" % name
        return True

    def upgrade(self, name):
        """Replace a value stub with the type it turns out to be.

        The name was first met in expression position, so it got a value
        stub.  A diagnostic now says it is used as a class or namespace
        qualifier (``Name::member``), which a value stub cannot satisfy.  A
        type from the type library wins; otherwise an empty class definition
        replaces the stub, which gives later ``no member named`` diagnostics
        a body to splice their members into.
        """
        cur = self.decls.get(name)
        if cur is None or cur.startswith("__stub_val"):
            decl = self._from_til(name)
            if decl:
                self.decls[name] = decl
                self._link(decl, name)
                return True
            self.decls[name] = "struct %s { };" % name
            return True
        return False

    def add_member(self, owner, member):
        if owner == "__stub_val":
            # the object's type is a value stub, whose member is unknown:
            # give the shared value stub type that member so the access is
            # legal, instead of retrying forever on a struct with no body.
            if member in self.valmembers:
                return False
            self.valmembers.add(member)
            return True
        if owner not in self.decls:
            self.add_type(owner)
        d = self.decls.get(owner)
        if not d or "{" not in d:
            return False
        lst = self.members.setdefault(owner, [])
        if member in lst:
            return False
        lst.append(member)
        # the printed code spells a qualified member as ``Class::member``, and
        # the type library holds only the mangled symbol, so a scalar type is
        # looked up through the demangled names instead of the stub default.
        ty = _qualified_types().get("%s::%s" % (owner, member))
        if ty:
            self.member_types[(owner, member)] = ty
        return True


    def add_funcmember(self, owner, member, decl):
        """Declare ``member`` as a member function of ``owner``.

        An out-of-line definition that spells the object pointer as an
        explicit parameter only matches a member declaration listing the same
        parameter types, so the declaration comes from the definition's own
        signature with the parameter names left out.
        """
        if not decl:
            return False
        if owner not in self.decls:
            self.add_type(owner)
        d = self.decls.get(owner)
        if not d or "{" not in d:
            return False
        dct = self.funcmembers.setdefault(owner, {})
        if dct.get(member) == decl:
            return False
        dct[member] = decl
        return True

    # -- emission ---------------------------------------------------------
    def preamble(self):
        emitted = set()
        defs = []
        fwds = []
        alias_fwds = []

        def body_of(name):
            d = self.decls[name]
            ms = self.members.get(name)
            if ms and "{" in d:
                i = d.index("{")
                ins = []
                for m in ms:
                    if "%s::%s" % (name, m) in d:
                        # the declaration itself spells ``Owner::member`` as a
                        # type, so the name is nested, not a data member: a
                        # nested typedef of the value stub resolves that use.
                        ins.append("typedef __stub_val %s;" % m)
                    else:
                        ins.append("static %s %s;" % (self.member_types.get(
                            (name, m), "__stub_val"), m))
                d = d[:i + 1] + " ".join(ins) + d[i + 1:]
            fs = self.funcmembers.get(name)
            if fs and "{" in d:
                i = d.index("{")
                d = d[:i + 1] + " ".join(
                    fs[k] for k in sorted(fs)) + d[i + 1:]
            return _qualify_shadowed(d, self.decls)

        def emit(n, stack):
            if n in emitted or n not in self.decls or n in stack:
                return
            stack.add(n)
            text = body_of(n)
            hard = value_deps(text, n, self.decls)
            # A by-value dependency must be complete first.  Pointer-only
            # dependencies are already covered by the forward declarations
            # above, so they are deliberately not walked from here: doing so
            # used to drag an unrelated, still-unfinished subtree into the
            # middle of this one (Project -> ... -> DblLstBase ->
            # DblLstBaseVtbl_u -> ... -> DblLstElm -> Projitemdef -> Project),
            # so DblLstElm was emitted before DblLstBase was ever completed
            # and every by-value member of that family became an
            # incomplete-type error.  The outer loop emits them later.
            for dep in sorted(hard):
                emit(dep, stack)
            emitted.add(n)
            defs.append(body_of(n))
            stack.discard(n)

        for n in sorted(self.decls):
            m = _TAGDEF.match(self.decls[n])
            if not m:
                continue
            # only structs and unions can be forward declared in C++
            if m.group(1) == "enum":
                continue
                continue
            fwds.append("%s %s;" % (m.group(1), m.group(2)))
        # Only an alias caught in a dependency cycle needs a forward typedef:
        # otherwise emit() already orders its definition ahead of its users.
        dep = {}
        for n in self.decls:
            dep[n] = [m for m in set(IDENT.findall(self.decls[n]))
                      if m != n and m in self.decls]
        state = {}
        cyc = set()

        def walk(n, path):
            state[n] = 1
            path.append(n)
            for m in dep[n]:
                if state.get(m) == 1:
                    cyc.update(path[path.index(m):])
                elif state.get(m) is None:
                    walk(m, path)
            path.pop()
            state[n] = 2

        for n in sorted(dep):
            if state.get(n) is None:
                walk(n, [])

        seen_af = set()

        def alias_fwd(n):
            if n in seen_af or n not in self.decls:
                return
            m = _ALIAS.match(self.decls[n])
            if not (m and m.group(2) == n):
                return
            src = m.group(1)
            if src not in self.decls:
                return
            seen_af.add(n)
            alias_fwd(src)
            # An alias may only name a tag its own source has already
            # typedef'd, so a source declared as ``typedef struct TAG SRC;``
            # contributes that typedef ahead of the alias that uses it.
            mt = re.search(r"\btypedef\s+(struct|union)\s+(\w+)\s+(\w+)\s*;",
                           self.decls.get(src, ""))
            if mt and mt.group(3) == src:
                lead = "typedef %s %s %s;" % (mt.group(1), mt.group(2), src)
                if lead not in alias_fwds:
                    alias_fwds.append(lead)
            alias_fwds.append("typedef %s %s;" % (src, n))

        for n in sorted(cyc):
            alias_fwd(n)
        for n in sorted(self.decls):
            emit(n, set())
        base = list(BASE)
        if self.valmembers:
            ins = ["  static __stub_val %s;" % m for m in sorted(self.valmembers)]
            base = base[:base.index("struct __stub_val {") + 1] + ins + \
                   base[base.index("struct __stub_val {") + 1:]
        return _fix_elaboration(
            "\n".join(base + fwds + alias_fwds + defs), self.decls)

    # -- the diagnostic loop ---------------------------------------------
    def run(self, body, args, index, max_rounds=40):
        """Parse repeatedly, adding one stub per name clang reports unknown.

        The loop stops as soon as a round changes no declaration, so the
        remaining diagnostics are real defects in the function text rather
        than anything a further stub could resolve.
        """
        body = _legalize_this_param(body)
        rounds = []
        started = time.time()
        for _rnd in range(max_rounds):
            if _over_budget(started):
                # Out of time: stop asking clang for more stubs.  The caller
                # gets the diagnostics of the last completed round together
                # with a short round list, which is how an unfinished pass is
                # told apart from one that converged.
                break
            src = self.preamble() + "\n" + body
            before = (dict(self.decls),
                      dict((k, list(v)) for k, v in self.members.items()),
                      dict((k, dict(v)) for k, v in self.funcmembers.items()),
                      set(self.valmembers))
            tu = index.parse("t.cpp", args=args,
                             unsaved_files=[("t.cpp", src)])
            diags = list(tu.diagnostics)
            for d in diags:
                msg = d.spelling
                m = _OUT_OF_LINE.match(msg)
                if m:
                    decl = _method_decl(tu, m.group(2), m.group(1))
                    self.add_funcmember(m.group(2), m.group(1), decl)
                    continue
                m = _MISSING_CTOR.match(msg)
                if m:
                    # the stub class declares no constructor at all, so any
                    # argument list is rejected: a variadic template
                    # constructor accepts every shape the call site can have
                    owner = m.group(1)
                    if IDENT.fullmatch(owner):
                        self.add_funcmember(
                            owner, "__ctor",
                            "template <class... A> %s(A ...);" % owner)
                    continue
                m = _IMPLICIT_DTOR.match(msg) or _IMPLICIT_CTOR.match(msg)
                if m:
                    # the out-of-line definition is the only place the class
                    # and the signature are named
                    kind = ("DESTRUCTOR" if _IMPLICIT_DTOR.match(msg)
                            else "CONSTRUCTOR")
                    found = _implicit_decl(tu, kind)
                    if found:
                        self.add_funcmember(found[0], found[1], found[2])
                    continue
                m = _ENUM_INT_MIX.match(msg)
                if m and self.relax_enum_to_int(m.group(1), body):
                    # the enum was rewritten as an integer alias, which is a
                    # declaration change: re-parse with it and reassess
                    continue
                m = None
                for rx in _MISSING:
                    m = rx.match(msg)
                    if m:
                        break
                if not m:
                    continue
                if len(m.groups()) == 2:
                    self.add_member(m.group(2), m.group(1))
                    continue
                name = m.group(1)
                if not IDENT.fullmatch(name):
                    continue
                if msg.startswith("redefinition of"):
                    self.drop_global(name)
                elif msg.startswith(("use of undeclared identifier",
                                     "call to undeclared", "call to function")):
                    self.add_value(name)
                elif "is not a class" in msg:
                    self.upgrade(name)
                elif self.decls.get(name) is None:
                    self.add_type(name)
                elif "{" not in self.decls[name]:
                    decl = self._from_til(name)
                    if decl:
                        self.decls[name] = decl
                        self._link(decl, name)
            # count real changes only: a stub that changes nothing would
            # otherwise keep the loop spinning until the round limit.
            added = sum(1 for k, v in self.decls.items()
                        if before[0].get(k) != v)
            added += len(self.valmembers - before[3])
            for store, snap in ((self.members, before[1]),
                                (self.funcmembers, before[2])):
                added += sum(1 for k, v in store.items() if snap.get(k) != v)
            rounds.append((len(diags), added))
            if added == 0:
                break
        src = self.preamble() + "\n" + body
        tu = index.parse("t.cpp", args=args, unsaved_files=[("t.cpp", src)])
        return tu, list(tu.diagnostics), rounds


# -- libclang plumbing -------------------------------------------------------

def _cindex():
    """Import ``clang.cindex`` and load libclang once, or return None.

    The library path is only configured before the first binding call:
    ``Config.set_library_path`` raises once ``Config.loaded`` is true, and
    the ``libclang`` module object stays alive for the rest of the IDA
    process, so a second configuration attempt would throw away the work.
    """
    global _CI
    if _CI is not None:
        return _CI
    try:
        import clang.cindex as ci
    except Exception:
        return None
    if not ci.Config.loaded:
        try:
            import clang
            native = os.path.join(os.path.dirname(clang.__file__),
                                  "native")
            if os.path.isdir(native):
                ci.Config.set_library_path(native)
        except Exception:
            pass
        # the DLL ships with the wheel and need not match the version
        # string the bindings check for
        try:
            ci.Config.compatibility_check = False
        except Exception:
            pass
    _CI = ci
    return _CI



def _index(ci):
    """One reusable ``clang.cindex.Index`` for this IDA process."""
    global _INDEX
    if _INDEX is None:
        _INDEX = ci.Index.create()
    return _INDEX


#: Wall-clock seconds a stub pass may spend before it stops and reports the
#: diagnostics it has.  The round loop is bounded by ``max_rounds`` as well,
#: but only a time cap survives a function whose every round is expensive:
#: a 900-line function needs 14 rounds and about 4.5 s on this machine, and a
#: pass interrupted by the caller's time budget used to return zero errors,
#: which reads like a clean compile.  Stopping here at least leaves the
#: diagnostics of the last completed round for the caller to report.
STUB_BUDGET_SECONDS = 20.0


def _over_budget(started):
    """True when a stub pass that began at ``started`` has run out of time."""
    return (time.time() - started) > STUB_BUDGET_SECONDS


def _warn(message):
    """Report a failure in the output window without raising."""
    try:
        import ida_kernwin
        ida_kernwin.msg("[HexRays-CppFormatter] clang: %s\n" % (message,))
    except Exception:
        pass
class _Diag:
    """One clang diagnostic copied out of a live translation unit.

    A ``CXDiagnostic`` belongs to the translation unit that produced it, and
    the ``clang.cindex`` bindings dispose that unit as soon as the last
    Python reference to the ``TranslationUnit`` is dropped.  Reading a field
    of such a diagnostic afterwards faults inside libclang (an internal
    assertion on a freed context), so the diagnostics a caller sees are made
    from these plain records, filled while the unit is still alive.
    """

    __slots__ = ("severity", "line", "column", "spelling")

    def __init__(self, severity, line, column, spelling):
        self.severity = severity
        self.line = line
        self.column = column
        self.spelling = spelling

    def __repr__(self):
        return ("_Diag(severity=%r, line=%r, column=%r, spelling=%r)"
                % (self.severity, self.line, self.column, self.spelling))


def _snapshot(diag):
    """Copy a libclang diagnostic into a plain :class:`_Diag` record."""
    loc = diag.location
    return _Diag(diag.severity, loc.line, loc.column, diag.spelling)
def parse(text):
    """Parse one translation unit, returning ``(tu, error_diagnostics)``."""
    ci = _cindex()
    if ci is None:
        return None, []
    tu = _index(ci).parse("t.cpp", args=PARSE_ARGS,
                          unsaved_files=[("t.cpp", text)])
    errs = [_snapshot(d) for d in tu.diagnostics
            if d.severity >= ci.Diagnostic.Error]
    return tu, errs


def check_function(text, max_rounds=40):
    """Check that one function's printed text compiles after stubbing.

    Returns ``(errors, preamble, stubs)``: the error diagnostics that remain
    once clang stops reporting unknown names, the stub preamble that was
    needed, and the number of stub declarations.  ``errors`` is empty when
    libclang is unavailable, so callers can tell that case apart by testing
    the preamble as well.

    Raises :class:`ClangCheckIncomplete` when the stub pass could not run to
    completion (time budget exhausted, round limit reached while stubs were
    still being added, or an exception inside the bindings).  That case must
    not look like a clean compile, so it is an error rather than an empty list.

    Returns ``(errors, preamble, stubs)``: the error diagnostics that remain
    once clang stops reporting unknown names, the stub preamble that was
    needed, and the number of stub declarations.  ``errors`` is empty when
    libclang is unavailable, so callers can tell that case apart by testing
    the preamble as well.

    ``stubs`` counts the top-level stub declarations, one per name clang
    reported unknown.  A member spliced into an already-stubbed struct body
    (its data members and any member function declaration added for an
    out-of-line definition) belongs to that struct's declaration, so it is
    not counted separately.
    """
    ci = _cindex()
    if ci is None:
        return [], "", 0
    builder = StubBuilder()
    try:
        tu, diags, rounds = builder.run(text, PARSE_ARGS,
                                        _index(ci), max_rounds)
    except Exception as exc:
        _warn("stub pass failed: %r" % (exc,))
        raise ClangCheckIncomplete("stub pass interrupted: %r" % (exc,))
    # ``rounds`` records (diagnostics, stubs_added) per round.  A pass cut
    # short by the time budget ends with an empty list (it broke before the
    # first round) or before ``max_rounds`` with its last round still adding
    # stubs.  In both cases the diagnostics it carries are only the ones clang
    # had reached; reporting them as final would answer for the interruption
    # rather than for the text.
    if not rounds or (len(rounds) < max_rounds and rounds[-1][1] > 0):
        raise ClangCheckIncomplete(
            "stub pass stopped after %d round(s), %d diagnostic(s) left"
            % (len(rounds), len(diags)))
    npre = len(builder.preamble().split("\n"))
    # ``diags`` are libclang diagnostics owned by ``tu``, which is released as
    # soon as this function returns.  Copy them into plain records here, while
    # the unit is still alive: reading a diagnostic afterwards faults inside
    # libclang (an internal assertion on its freed context).
    errs = [_snapshot(d) for d in diags if d.location.line > npre]
    del tu
    return errs, builder.preamble(), len(builder.decls)


class ClangCheckIncomplete(RuntimeError):
    """Raised when the stub pass could not run to completion.

    An incomplete pass has no trustworthy diagnostic list: the names clang
    would still have complained about are the ones the pass never got to
    stub.  Returning an empty error list in that state would be read as a
    clean compile, so :func:`check_function` raises this instead.
    """


def _call_counts(tu):
    """How many times each callee is called in the parsed text."""
    counts = collections.Counter()
    if tu is None:
        return counts
    for cur in tu.cursor.walk_preorder():
        if cur.location.file is None:
            continue
        if cur.kind == cur.kind.CALL_EXPR and cur.spelling:
            counts[cur.spelling] += 1
    return counts


def _defined_functions(tu):
    """Names of the functions the parsed text defines at file scope."""
    out = set()
    if tu is None:
        return out
    for cur in tu.cursor.get_children():
        if cur.location.file is None:
            continue
        if (cur.kind == cur.kind.FUNCTION_DECL
                and cur.is_definition() and cur.spelling):
            out.add(cur.spelling)
    return out


def ast_consistency(before, after):
    """Compare the two texts as syntax trees, not as strings.

    *Before* is the printed pseudocode and *after* the rewritten text.  A
    rewrite is allowed to move code into helpers, so the function definitions
    may only grow (the host must survive and the helpers are new).  The calls
    may not shrink: the split duplicates a call only where a region is
    reached twice, and that shows up as a count that grew, never one that
    fell.  Returns ``(lost_calls, lost_defs, added_defs)``; the first two are
    empty when the transformation kept the logic.

    A parse of text that still has unknown names yields a partial tree, so a
    non-empty result is evidence of a real loss while an empty one is only as
    strong as the parse that produced it.
    """
    ci = _cindex()
    if ci is None:
        return {}, set(), set()
    tu_a, _ = parse(before)
    tu_b, _ = parse(after)
    ca, cb = _call_counts(tu_a), _call_counts(tu_b)
    lost_calls = {k: ca[k] - cb[k] for k in ca if ca[k] > cb[k]}
    da, db = _defined_functions(tu_a), _defined_functions(tu_b)
    return lost_calls, da - db, db - da
