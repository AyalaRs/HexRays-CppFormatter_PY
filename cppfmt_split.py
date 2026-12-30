"""Structural splitting of large Hex-Rays functions into helper functions.

Third pass module of the plugin, next to ``cppfmt_calls.py``.  Like every
other pass it works on the printed pseudocode only
(``cfunc_t.get_pseudocode()`` / ``sv[i].line``): no ctree node is mutated and
nothing is re-printed by Hex-Rays.  A working line remembers the printed line
it was printed from, so the colour tags are spliced back from that original
around whatever indentation the pass settled on; only text the pass builds
itself is plain.

What it does
------------

When the printed body of a function is "hot" - many statements, deeply
nested ``if`` blocks, a long declaration block of locals (the long-lived
``stack_ctx`` style frame), or many ``return`` exits - the pass extracts a
run of consecutive statements into a new helper function and leaves one call
behind::

    // caller, before                        // caller, after
    if ( MsoOffice_dword_309C271C == 0 )     if ( MsoOffice_dword_309C271C == 0 )
    {                                        {
      ... 100 statements ...                   {
                                                 int st_part1 = MsoFInitOffice_part1(...);
                                                   ...
                                                 if ( st_part1 == 1 ) goto LABEL_52;
                                                 if ( st_part1 == 2 ) return 0;
                                               }
      ...                                      ...
    }                                        }

and, appended after the caller's closing brace::

    // MsoFInitOffice_part1: split out of MsoFInitOffice (0x306C1E11) by HexRays-CppFormatter.
    //   status: 0 = continue, 1 = goto LABEL_52, 2 = return 0
    int __cdecl MsoFInitOffice_part1(TYPE *pX, int &counter)
    {
      _BYTE abyDibBits[288];        // moved here: used only by this part
      ...
      if ( !something ) {
        SetLastError(0xE0040001);
        return 1;                   // was: goto LABEL_52;
      }
      ...
      return 0;                     // fell through
    }

Parameters use C++ spellings so the moved statements stay textually intact:
a local the region only reads is a by-value parameter, one it writes is a
reference parameter (``T &x``), and an array local is a reference to the
array (``T (&x)[N]``) so ``sizeof(x)`` still works.  A local that the region
uses and nothing else in the caller uses is *moved* into the helper as its
own declaration instead, which is what actually shortens a long declaration
block.  A caller argument used by the region becomes a parameter the same
way.

Pure ``return`` / ``goto`` exits
--------------------------------

A region may contain ``return <literal>;`` and ``goto LABEL;`` as long as the
label is not defined inside the region.  In that case the helper returns an
``int`` status: status 0 falls through, every distinct action (a ``goto``
target, or a returned literal) gets its own status number, and the call site
dispatches on it, as shown above.  ``return`` with a computed expression is
left alone here except for the simple last-run case: when the region ends the
caller's body, holds no ``goto`` and every ``return`` in it returns the same
text, the helper simply inherits the caller's return type and the call site
becomes ``return helper(...);``.

Restrictions (a region is only extracted when all of them hold)
---------------------------------------------------------------

* it is a run of complete statements at one indentation level, so no brace,
  label or ``if``/``else`` pair is cut in half;
* it defines no label, contains no ``case``/``default``, and every
  ``break``/``continue`` in it is enclosed by a loop (or switch) that lies
  entirely inside the region;
* a whole ``case`` arm is the one exception, and only when the per-arm search
  takes it as a single unit: the arm's trailing ``break`` leaves the caller's
  ``switch`` and travels back as a status;
* the caller keeps at least one statement outside the run, and the number of
  parameters fits :data:`MAX_PARAMS`;
* no local the region touches is one whose declaration the pass cannot read
  (a function pointer, for instance), and no ``sizeof`` is applied to a local
  array that would have to be passed by value.

A member function (``int __thiscall CFoo::Bar(...)``) is split the same way.
Its class cannot stay as a ``::`` qualification on a free helper, so it is
folded into the helper name (``CFoo_Bar_part1``); the comment above the helper
still names the member it came from.  Hex-Rays prints the object pointer of a
``__thiscall`` function as a parameter called ``this``, which is a keyword and
so cannot name a parameter of the helper: inside the helper it is renamed
(``this_``, or ``this__`` when the run already uses ``this_``), while the call
site keeps passing the caller's own name.

A constructor (``CFoo *__thiscall CFoo::CFoo(...)``, or the MSVC mangling
``??0<Class>@@...`` when the header is unqualified) is split by a stricter
rule: its body is mostly straight-line field initialisation and argument
copying, which is not what makes a function hard to read, so only a run that
holds a conditional or a loop is ever extracted.  A constructor that holds
neither is left whole.

Selection
---------

Only a calm run is extracted: one whose own statement count stays under
``HOT_LINES``, whose own brace nesting stays under ``INDENT_LIMIT`` and which
holds fewer than ``HOT_RETURNS`` exits.  A run that is itself hot is never
promoted to a helper -- doing so would just move the complexity into another
function -- so the pass stops instead of creating one.

Among the calm candidates the run needing fewest parameters is preferred
(:data:`SOFT_PARAMS` and twice that split the candidates into three tiers),
and within a tier the one holding the most statements, so the caller gets
shortest soonest.  The pass repeats (up to :data:`MAX_SPLITS` helpers per call)
until the body is no longer hot or no calm run is left.

Per-``case`` arms
-----------------

A ``switch`` arm is a run the ordinary search can never cut: every arm starts
at a ``case`` label, and the label rule refuses to split across a label run.
The per-arm search therefore offers one more candidate per arm of every
``switch`` in the body, on top of -- never instead of -- the whole-run
candidates, so a run that is a complete arm is split as a unit while the
``switch`` itself stays in the caller.

An arm is admitted only when it is the whole body of one ``case`` (or a label
group ending in one), its statements parse as a single block at the label
indent plus two, its size lies between :data:`MIN_EXTRACT_STMTS` and
:data:`MAX_EXTRACT_STMTS`, and it is calm.  Two further refusals keep the
control flow intact:

* no ``goto`` inside the arm may target a label defined in a *sibling* arm of
  the same ``switch`` (checked against the labels it references), because the
  jump would then cross a ``case`` boundary once the arm moves; the arm is
  skipped instead;
* the arm's own trailing ``break`` is the only ``break`` allowed to leave the
  region: it becomes a status the caller turns back into ``break;`` at the
  call site.

``case`` values, ``default`` labels and the ``switch`` header stay where they
were, so the emitted switch remains a valid C++ ``switch`` statement.

Recognition follows the shape the compiler emitted, not printed ``switch`` text.
Three shapes are recognised and all three feed the same per-arm search:

* contiguous case values compile to a jump table, printed back as a ``switch``
  with its ``case`` labels at one indent column (:func:`_case_groups`);
* scattered values compile to a subtraction ladder, one ``v = base - N;`` per
  case each followed by a same-level ``v == 0`` / ``v != 0`` test, the case
  value being the running sum of the deltas subtracted so far plus the tested
  constant (:func:`_delta_steps`, :func:`_delta_chains`, :func:`_delta_groups`,
  :func:`_delta_arms`); such a group has no label column and each arm sits at
  the indent of its own branch;
* values the compiler tested one by one print as repeated ``if ( expr == K )``
  / ``else if ( expr != K )`` guards on one identical non-compound expression
  (:func:`_lit_groups`), where :data:`_LIT_KEY_TOKENS` refuses a compound left
  operand.

Measured on the targets, ``CmdFDispatchCommand`` (0x510273) gives 3
``_case_groups`` entries, one per ``switch`` in the body: the outer switch has 69
arms over the 189 printed labels of its body (a run of consecutive labels is one
arm), and the two switches nested inside it have 6 and 27 arms.  It also gives 1
``_lit_groups`` group of 10 arms, with no ladder: its three ``- N`` assignments
feed callee arguments, not a same-level guard.

The candidate actually emitted is checked as text before the host is touched:
its braces, parentheses and brackets must balance, it must do more than repeat
the declarations it moved, it may name no host local it was not passed, and
it must still be calm once the declarations that moved in and the status
``return``s that replaced the ``goto``s are counted.
A candidate that fails any of these is skipped in favour of the next one.
"""

import bisect
import re

import ida_lines

# --- tuning ------------------------------------------------------------------

#: A body line indented deeper than this many levels makes the function hot.
INDENT_LIMIT = 7

#: More statement lines than this makes the body "large".
HOT_LINES = 45

#: More locals than this is a long-lived stack frame.
HOT_LOCALS = 20

#: More ``return`` statements than this is a multi-exit function.
HOT_RETURNS = 4

#: Smallest run worth moving into a helper, in statement lines.
MIN_EXTRACT_STMTS = 6

#: Largest run moved into one helper, in statement lines.
MAX_EXTRACT_STMTS = 120

#: Helpers created for one function in one call of the pass.
MAX_SPLITS = 32

#: ``MAX_SPLITS`` is a safety limit rather than the binding constraint: the pass
#: stops on its own when no candidate is left, and no run needing more than
#: ``MAX_PARAMS`` parameters is ever taken.  The per-``case`` arm helpers arrive
#: only after the whole-run helpers, so a body with many short cases needs room:
#: measured over the two target functions and two Mso97rt subjects, the pass
#: stops after 12, 9 and 25 helpers, and the widest helper -- a 21-statement
#: switch arm with a ``break`` exit -- takes 13 parameters.

#: A run needing at most this many parameters is preferred.
SOFT_PARAMS = 6

#: No run needing more parameters than this is ever taken.
MAX_PARAMS = 18

#: After a split the caller must still hold at least this many statement lines,
#: so a function that is hot only by length does not collapse into a wrapper
#: that merely calls the helper just cut out of it.
MIN_KEEP_STMTS = 8

#: ... and at least this fraction of the original body, for the same reason.
KEEP_FRACTION = 0.25

_CALL_CONVS = ("__stdcall", "__cdecl", "__thiscall", "__fastcall", "__usercall",
               "__vectorcall", "__clrcall", "__swiftcall")

#: A parameter may not carry one of these names into emitted C++.  Hex-Rays
#: spells the ``this`` pointer of a ``__thiscall`` function as a plain
#: parameter called ``this``; a free helper that takes that pointer needs a
#: legal name, so the split pass renames it for the helper only.
_CXX_KEYWORDS = frozenset("""
alignas alignof and and_eq asm auto bitand bitor bool break case catch char
class compl const constexpr const_cast continue decltype default delete do
double dynamic_cast else enum explicit export extern false float for friend
goto if inline int long mutable namespace new noexcept not not_eq nullptr
operator or or_eq private protected public register reinterpret_cast return
short signed sizeof static static_assert static_cast struct switch template
this thread_local throw true try typedef typeid typename union unsigned using
virtual void volatile wchar_t while xor xor_eq
""".split())

_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:\s*$")
_GOTO_RE = re.compile(r"\bgoto\s+([A-Za-z_][A-Za-z0-9_]*)")
_RETURN_RE = re.compile(r"^return\s*(.*?);\s*$")
_LITERAL_RE = re.compile(
    r"^(?:-?(?:0x[0-9A-Fa-f]+|\d+)[uUlL]*|true|false|nullptr|NULL)$")
_KEYWORD_RE = re.compile(r"^(if|else|for|while|do|switch)\b")
_SWITCH_LABEL_RE = re.compile(r"^(case\b|default\s*:)")
_BREAK_RE = re.compile(r"^(break|continue)\b")
_RETURN_WORD_RE = re.compile(r"\breturn\b")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_GOTO_STMT_RE = re.compile(r"^goto\s+([A-Za-z_][A-Za-z0-9_]*)\s*;\s*$")
_COND_GOTO_RE = re.compile(
    r"^if\s*\((.*)\)\s*goto\s+([A-Za-z_][A-Za-z0-9_]*)\s*;\s*$")
_HELPER_CALL_RE = re.compile(r"\b[A-Za-z_]\w*_part\d+\s*\(")

#: A scattered ``switch`` compiles to a nested subtraction ladder: the compiler
#: subtracts one case delta per test and jumps past the next test when the
#: difference is not zero.  The value of a test is the running sum of the
#: deltas subtracted so far plus the constant the guard compares against.
_DELTA_ASSIGN_RE = re.compile(
    r"^([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\s*-\s*(\d+)\s*;$")
_INT_EQ_RE = re.compile(r"^if\s*\(\s*([A-Za-z_]\w*)\s*==\s*(\d+)\s*\)$")
_INT_NE_RE = re.compile(r"^if\s*\(\s*([A-Za-z_]\w*)\s*!=\s*(\d+)\s*\)$")
#: ``if ( expr == K )`` / ``else if ( expr != K )``: one arm of a switch whose
#: case values the compiler tested individually rather than through a ladder.
_LIT_COND_RE = re.compile(
    r"^(?:else\s+)?if\s*\(\s*(.+?)\s*(==|!=)\s*"
    r"(-?(?:0[xX][0-9A-Fa-f]+|\d+)[uUlL]*)\s*\)$")
#: Tokens that mark a left operand as a compound expression rather than the one
#: value a dispatch tests: ``x == 1 && y`` is a boolean, not a ``case`` guard.
_LIT_KEY_TOKENS = ("&&", "||", "==", "!=", "<", ">", "?", ":", "+", "-",
                   "*", "/")

_FNPTR_DECL_RE = re.compile(
    r"\(\s*(?:__[A-Za-z0-9_]+\s+)?\*+\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*\(")
_TYPE_TEXT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_:\s\*]*$")

#: IDA's own declarator forms the pass cannot express in C++.
#: ``__shifted(T,n)`` marks a pointer the decompiler knows to be adjusted and
#: prints the adjusted type inside the declarator: ``T *__shifted(T,2) name;``.
#: The declared name sits after the parenthesised form, so it is stripped away
#: by :func:`_opaque_decl_name` instead of being read as a function call.
_DECL_QUALIFIER_RE = re.compile(r"(?:__shifted|__unaligned)\s*\([^()]*\)")
_WRITE_TAIL = (
    r"(?:[+\-*/%&|^]|<<|>>)?=(?!=)|\+\+|--")
_QUALIFIERS = ("const", "volatile", "unsigned", "signed", "struct", "class",
               "enum", "union")
_SCALARS = set("""
void bool char wchar_t short int long float double signed unsigned
_BYTE _WORD _DWORD _QWORD BYTE WORD DWORD QWORD INT8 INT16 INT32 INT64 UINT8
UINT16 UINT32 UINT64 __int8 __int16 __int32 __int64 __int128 size_t ssize_t
int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t
HRESULT LRESULT WPARAM LPARAM HANDLE HINSTANCE HWND HBITMAP HGDIOBJ HMENU
HFONT HPEN HBRUSH HICON HDC DWORD_PTR ULONG_PTR LONG_PTR ULONG LONG UINT USHORT
SHORT WORD _BOOL DWORD32 DWORD64 BOOL WCHAR CHAR
""".split())


# --- small text helpers ------------------------------------------------------

def _indent(text):
    return len(text) - len(text.lstrip(" "))


class _Line(str):
    """A working line that remembers the printed line it came from.

    The pass works on plain text, since colour tags would corrupt its
    delimiter counting, but a line it only re-indents, or leaves alone,
    should still come out coloured.  ``src`` is the index of the original in
    the printed vector; text the pass builds itself has ``src`` set to
    ``None`` and is written back plain.
    """

    __slots__ = ("src",)

    def __new__(cls, text, src=None):
        line = str.__new__(cls, text)
        line.src = src
        return line

    def rstrip(self, chars=None):
        return _Line(str.rstrip(self, chars), self.src)


def _restore_line(raw, indent):
    """``raw`` with its indentation replaced by ``indent``, tags kept.

    The tags in front of the first plain character stay in front of the new
    indentation and the rest of the line is copied from the old indentation
    on, so every colour span and address overlay of the original survives.
    A line whose plain text is empty carries only address overlays: there is
    no text to indent, and it is returned unchanged.
    """
    plain = ida_lines.tag_remove(raw)
    if not plain:
        return raw
    old = _indent(plain)
    if old:
        head = raw[:ida_lines.tag_advance(raw, 1) - 1]
        tail = raw[ida_lines.tag_advance(raw, old):]
    else:
        head, tail = "", raw
    return head + " " * indent + tail


_CODE_CACHE = {}


def _code(text):
    """The line up to a trailing ``//`` comment, stripped.

    The candidate search calls this for every line of every candidate run, so
    the split is memoised: the lines are plain strings and the result depends
    on nothing else.  The cache is cleared when it grows past the largest body
    the pass handles, so a long IDA session does not keep growing it.
    """
    got = _CODE_CACHE.get(text)
    if got is None:
        plain = ida_lines.tag_remove(text) if "\x01" in text or "\x02" in text else text
        got = plain.split("//", 1)[0].strip()
        if len(_CODE_CACHE) > 20000:
            _CODE_CACHE.clear()
        _CODE_CACHE[text] = got
    return got


def _next_ne(pre, i, last):
    """Index of the first non-blank line in ``[i, last)``, or None."""
    j = i
    while j < last:
        if pre[j].strip():
            return j
        j += 1
    return None


_OP_START_RE = re.compile(
    r"^(?:&&|\|\||->|<<|>>|==|!=|<=|>=|[-+*/%&|^?:,.])")


def _balance_delta(code):
    """Net count of ``(`` / ``[`` against ``)`` / ``]`` in ``code``.

    String and character literals are skipped: a parenthesis or bracket that
    sits inside one is text, not structure.  Comments are already gone because
    callers pass the result of ``_code``.
    """
    delta = 0
    i = 0
    n = len(code)
    quote = None
    while i < n:
        ch = code[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == '"' or ch == "'":
            quote = ch
        elif ch == "(" or ch == "[":
            delta += 1
        elif ch == ")" or ch == "]":
            delta -= 1
        i += 1
    return delta


def _stmt_end(pre, i, last):
    """Index of the last physical line of the statement starting at ``i``.

    A statement covers the header line plus every continuation line that is
    still needed to close its brackets, and, once the brackets are balanced,
    any further line that carries on the expression with a leading operator.
    A line that begins a statement block (``if``, ``else``, ``for``, ``while``,
    ``do``, ``switch``) is never treated as needing an operator continuation:
    the line after such a header is its body, and the body may itself begin
    with a unary operator.
    """
    code = _code(pre[i])
    depth = _balance_delta(code)
    standalone = bool(_KEYWORD_RE.match(code)) or bool(_LABEL_RE.match(code))
    k = i
    while k < last:
        if depth > 0:
            j = _next_ne(pre, k + 1, last)
            if j is None:
                break
            k = j
            code = _code(pre[k])
            depth += _balance_delta(code)
            continue
        if standalone or code.endswith((";", "{", "}", ":")):
            break
        j = _next_ne(pre, k + 1, last)
        if j is None:
            break
        nxt = _code(pre[j])
        if not _OP_START_RE.match(nxt):
            break
        k = j
        code = nxt
        depth += _balance_delta(code)
    return k


def _balanced(pre, first, last):
    """True when lines ``first..last`` carry no open or negative bracket."""
    depth = 0
    for k in range(first, last + 1):
        depth += _balance_delta(_code(pre[k]))
        if depth < 0:
            return False
    return depth == 0


def _ident_tail(text):
    """``(name, array_suffix, start_of_name)`` for a declarator, or None."""
    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*(\[[^\]]*\])?\s*$", text)
    if not m:
        return None
    return m.group(1), (m.group(2) or ""), m.start()


_WRITTEN_CACHE = {}


def _written(text, name):
    """True when ``text`` stores into ``name`` itself (not through it).

    Called once per identifier token of every line of the body, so the
    result is memoised per line: a line's set of written names depends on
    nothing but the line.  ``None`` in the cache records a line with no
    store at all, which is the common case and skips the regex compile.
    """
    key = text
    got = _WRITTEN_CACHE.get(key)
    if got is None:
        got = _written_names(text)
        if len(_WRITTEN_CACHE) > 20000:
            _WRITTEN_CACHE.clear()
        _WRITTEN_CACHE[key] = got
    return name in got


_WRITTEN_NAMES_RE = re.compile(
    r"(?<![\w.>])(?<!\*)([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?:[+\-*/%&|^]=(?!=)|<<=|>>=|=(?!=)|\+\+|--)|"
    r"(?<![\w.>])(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)\b")


def _written_names(text):
    """The set of plain names ``text`` stores into directly."""
    names = set()
    for m in _WRITTEN_NAMES_RE.finditer(text):
        names.add(m.group(1) or m.group(2))
    for m in re.finditer(r"(?<![\w.>])&\s*([A-Za-z_][A-Za-z0-9_]*)\b", text):
        names.add(m.group(1))   # address taken: the callee may write through it
    return names


def _mentions(text, name):
    """True when ``name`` occurs in ``text`` as a plain identifier."""
    return re.search(r"(?<![\w.>])" + re.escape(name) + r"\b", text) is not None

def _param_name(name, taken):
    """A legal, unused parameter name for ``name``."""
    if name not in _CXX_KEYWORDS:
        return name
    cand = name + "_"
    while cand in _CXX_KEYWORDS or cand in taken:
        cand += "_"
    return cand


def _rename_ident(code, old, new):
    """Rename bare identifier ``old`` to ``new`` in one code line.

    String and character literals keep their text, and a member access
    (``x.old`` / ``x->old``) is left alone: only the plain identifier is the
    parameter.
    """
    out, i, n = [], 0, len(code)
    prev = ""            # last character emitted, ignoring spaces
    while i < n:
        ch = code[i]
        if ch in "\"'":
            j = i + 1
            while j < n:
                if code[j] == "\\":
                    j += 2
                    continue
                if code[j] == ch:
                    j += 1
                    break
                j += 1
            out.append(code[i:j])
            prev = ch
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (code[j].isalnum() or code[j] == "_"):
                j += 1
            word = code[i:j]
            member = prev == "." or (prev == ">" and
                                     "".join(out).rstrip().endswith("->"))
            out.append(word if (word != old or member) else new)
            prev = word[-1]
            i = j
            continue
        out.append(ch)
        if not ch.isspace():
            prev = ch
        i += 1
    return "".join(out)


def _rename_line(line, renames):
    """Apply the parameter renames to one body line, keeping its comment."""
    pos = line.find("//")
    head, tail = (line, "") if pos < 0 else (line[:pos], line[pos:])
    for old, new in renames.items():
        head = _rename_ident(head, old, new)
    return head + tail


def _split_top_level(text):
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _is_scalar_type(atype):
    """True for a type that is cheap and harmless to pass by value."""
    if "*" in atype or "(" in atype or "[" in atype:
        return True                       # pointers are passed by value
    toks = [t for t in atype.replace("&", " ").split()
            if t not in _QUALIFIERS]
    if not toks:
        return False
    return all(t in _SCALARS for t in toks)


# --- function header / body --------------------------------------------------

def _find_body(pre):
    """``(open_idx, close_idx)`` of the function body's outer braces."""
    open_idx = -1
    for i in range(len(pre)):
        if pre[i].strip() == "{" and _indent(pre[i]) == 0:
            open_idx = i
            break
    if open_idx < 0:
        return -1, -1
    for i in range(open_idx + 1, len(pre)):
        if _indent(pre[i]) == 0 and pre[i].strip().startswith("}"):
            return open_idx, i
    return -1, -1


def _header_text(pre, open_idx):
    """The prototype lines directly above the opening brace, joined."""
    parts = []
    k = open_idx - 1
    while k >= 0:
        s = pre[k].strip()
        if not s or s.startswith("//") or s.startswith("#"):
            break
        parts.insert(0, s)
        k -= 1
    return " ".join(parts)


def _parse_header(header):
    """``(name, return_type, [(type, name)], origin)`` from a prototype, or None.

    ``name`` is the name the helpers are built on; ``origin`` is the name as
    the caller spells it (a member function keeps its ``Class::`` prefix
    there, since that is what the comment on the helper should name).
    """
    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s*$", header, re.S)
    if not m:
        return None
    name = m.group(1)
    ret = header[:m.start(1)].strip()
    toks = [t for t in ret.split() if t not in _CALL_CONVS]
    ret = " ".join(toks).strip()
    # A member function is printed with its class between the return type and
    # the name: ``int __thiscall CMsoToolbar::fnWndProc(...)``.  The helper is
    # a free function, so the class cannot stay as a ``::`` qualification; it
    # is folded into the helper name instead (``CMsoToolbar_fnWndProc_part1``)
    # and the return type is what actually precedes it.
    scope = ""
    ms = re.search(r"((?:[A-Za-z_]\w*::)+)\s*$", ret)
    if ms:
        scope = ms.group(1)[:-2]
        ret = ret[:ms.start(1)].strip()
    if not ret or "(" in ret or "::" in ret or "<" in ret:
        return None                            # template / unexpected type
    args = []
    inner = m.group(2).strip()
    if inner and inner.replace(" ", "") != "void":
        for item in _split_top_level(inner):
            item = item.strip()
            if not item:
                continue
            if "(" in item or "[" in item:
                return None                    # fn pointer / array argument
            tail = _ident_tail(item)
            if tail is None:
                return None
            aname, arr, pos = tail
            if arr:
                return None
            atype = item[:pos].strip()
            if not atype:
                return None
            args.append((atype, aname))
    origin = name
    if scope:
        origin = scope + "::" + name
        name = scope.replace("::", "_") + "_" + name
    return name, ret, args, origin


def _parse_decl_line(text):
    """``(type_text, name, array_suffix)`` for a plain declaration line."""
    code = _code(text)
    if not code.endswith(";"):
        return None
    code = code[:-1].strip()
    if not code or "(" in code or "=" in code:
        return None
    if _KEYWORD_RE.match(code):
        return None
    tail = _ident_tail(code)
    if tail is None:
        return None
    name, arr, pos = tail
    atype = code[:pos].strip()
    if not atype:
        return None
    if not _TYPE_TEXT_RE.match(atype):
        return None

    return atype, name, arr


def _opaque_decl_name(text):
    """The declared name of a declaration the pass cannot type, or None.

    Two IDA spellings put the name inside the declarator.  A function-pointer
    local is printed as ``int (__stdcall *name)(args);``; an adjusted pointer as
    ``T *__shifted(T,2) name;``.  :func:`_parse_decl_line` rejects both, yet each
    line is still a declaration and belongs to the declaration block: leaving
    one out would end the block early and turn every local below it into a body
    statement.  Their names are reported so no run touching one is split.
    """
    code = _code(text)
    if not code.endswith(";"):
        return None
    m = _FNPTR_DECL_RE.search(code)
    if m is not None:
        atype = code[:m.start()].strip()
        if not atype or not _TYPE_TEXT_RE.match(atype):
            return None
        return m.group(1)
    m = _DECL_QUALIFIER_RE.search(code)
    if m is None or "=" in code:
        return None
    head = code[:m.start()].strip()
    if not head or not _TYPE_TEXT_RE.match(head):
        return None
    tail = _ident_tail(code[:-1].rstrip())
    if tail is None:
        return None
    return tail[0]


def _declarations(pre, open_idx, close_idx):
    """The declaration block right after the opening brace.

    Returns ``(line_indices, items, opaque)``.  ``items`` holds the plain
    declarations the pass can type; ``opaque`` holds the ``(line_idx, name)``
    of declarations whose type it cannot express, such as a function-pointer
    local.  Those lines still belong to the block: they end neither it nor
    the body, and their names are reported so no run touching one is split.
    """
    line_indices, items, opaque = [], [], []
    started = False
    for i in range(open_idx + 1, close_idx):
        s = pre[i].strip()
        if not s:
            continue
        parsed = _parse_decl_line(s)
        if parsed is None:
            name = _opaque_decl_name(s)
            if name is None:
                if started:
                    break
                continue
            started = True
            line_indices.append(i)
            opaque.append((i, name))
            continue
        started = True
        atype, name, arr = parsed
        line_indices.append(i)
        items.append((i, atype, name, arr))
    return line_indices, items, opaque




# --- statement structure -----------------------------------------------------

class _Unit(object):
    """One statement of a block."""

    __slots__ = ("head", "end", "kind", "braced", "body_first", "body_last",
                 "has_else", "else_first", "else_last", "labels", "gotos",
                 "returns", "breaks", "cases")

    def __init__(self, head, end, kind="simple", braced=False,
                 body_first=None, body_last=None):
        self.head = head
        self.end = end
        self.kind = kind
        self.braced = braced
        self.body_first = body_first
        self.body_last = body_last
        self.has_else = False
        self.else_first = None
        self.else_last = None
        self.labels = []
        self.gotos = []
        self.returns = []
        self.breaks = False
        self.cases = False

    def is_loop_or_switch(self):
        return self.kind in ("loop", "switch", "do")


def _keyword(code):
    m = _KEYWORD_RE.match(code)
    return m.group(1) if m else None


def _find_close(pre, open_idx, last, indent):
    for i in range(open_idx + 1, last):
        s = pre[i].strip()
        if s and _indent(pre[i]) == indent and s.startswith("}"):
            return i
    return None


def _branch(pre, start, last, indent):
    """The branch starting at line ``start`` (after a header).

    Returns ``(end, body_first, body_last, braced)``.
    """
    j = _next_ne(pre, start, last)
    if j is None:
        return start - 1, None, None, False
    if _indent(pre[j]) == indent and pre[j].strip().startswith("{"):
        close = _find_close(pre, j, last, indent)
        if close is None:
            return last - 1, j + 1, last, True
        return close, j + 1, close, True
    if _indent(pre[j]) > indent:
        sub = _parse_unit(pre, j, last, _indent(pre[j]))
        return sub.end, j, sub.end + 1, False
    return start - 1, None, None, False


def _parse_unit(pre, i, last, indent):
    code = _code(pre[i])
    if _LABEL_RE.match(code):
        return _Unit(i, i, "label")
    kw = _keyword(code)
    if kw is None:
        return _Unit(i, _stmt_end(pre, i, last), "simple")

    head_end = _stmt_end(pre, i, last)
    j = _next_ne(pre, head_end + 1, last)
    if j is None:
        return _Unit(i, head_end, "simple")

    kind = "loop" if kw in ("for", "while", "do") else kw

    if _indent(pre[j]) == indent and pre[j].strip().startswith("{"):
        close = _find_close(pre, j, last, indent)
        if close is None:
            return _Unit(i, last - 1, kind, True, j + 1, last)
        u = _Unit(i, close, kind, True, j + 1, close)
        if kw == "do":
            k = _next_ne(pre, close + 1, last)
            if k is not None and _indent(pre[k]) == indent and \
                    _code(pre[k]).startswith("while"):
                u.end = _stmt_end(pre, k, last)
            return u
        if kw == "if":
            k = _next_ne(pre, close + 1, last)
            if k is not None and _indent(pre[k]) == indent and \
                    _code(pre[k]).startswith("else"):
                u.end, u.else_first, u.else_last, _b = \
                    _branch(pre, _stmt_end(pre, k, last) + 1, last, indent)
                u.has_else = True
        return u

    if _indent(pre[j]) > indent:
        sub = _parse_unit(pre, j, last, _indent(pre[j]))
        u = _Unit(i, sub.end, kind, False, j, sub.end + 1)
        if kw == "if":
            k = _next_ne(pre, sub.end + 1, last)
            if k is not None and _indent(pre[k]) == indent and \
                    _code(pre[k]).startswith("else"):
                u.end, u.else_first, u.else_last, _b = \
                    _branch(pre, _stmt_end(pre, k, last) + 1, last, indent)
                u.has_else = True
        if kw == "do":
            k = _next_ne(pre, sub.end + 1, last)
            if k is not None and _code(pre[k]).startswith("while"):
                u.end = _stmt_end(pre, k, last)
        return u

    return _Unit(i, _stmt_end(pre, i, last), "simple")


def _scan_block(pre, first, last, indent):
    units = []
    i = first
    while i < last:
        s = pre[i].strip()
        if not s or _indent(pre[i]) != indent or s.startswith("}"):
            i += 1
            continue
        u = _parse_unit(pre, i, last, indent)
        if u.end < u.head:
            u.end = u.head
        units.append(u)
        i = u.end + 1
    return units


def _body_indent(pre, first, last):
    for i in range(first, last):
        if pre[i].strip():
            return _indent(pre[i])
    return 0


def _scan_flags(pre, u):
    for k in range(u.head, u.end + 1):
        code = _code(pre[k])
        if not code:
            continue
        if _LABEL_RE.match(code):
            u.labels.append(code.split(":", 1)[0])
        m = _GOTO_RE.search(code)
        if m:
            u.gotos.append(m.group(1))
        m = _RETURN_RE.match(code)
        if m:
            u.returns.append(m.group(1).strip())
        if _BREAK_RE.match(code):
            u.breaks = True
        if _SWITCH_LABEL_RE.match(code):
            u.cases = True


def _collect_blocks(pre, first, last, indent, blocks):
    """Parse every block of the body recursively: ``blocks`` gets
    ``(units, indent)`` entries."""
    units = _scan_block(pre, first, last, indent)
    if not units:
        return
    for u in units:
        _scan_flags(pre, u)
    blocks.append((units, indent))
    for u in units:
        if u.braced and u.body_first is not None:
            inner = _body_indent(pre, u.body_first, u.body_last)
            if inner > indent:
                _collect_blocks(pre, u.body_first, u.body_last, inner, blocks)
        if u.has_else and u.else_first is not None:
            inner = _body_indent(pre, u.else_first, u.else_last)
            if inner > indent:
                _collect_blocks(pre, u.else_first, u.else_last, inner, blocks)


def _stmt_spans(pre, first, last):
    """``(start, end)`` of each logical statement in ``[first, last]``.

    A statement that Hex-Rays folded over several physical lines is one
    statement, not one per line: the grouping comes from :func:`_stmt_end`, so
    the counts here agree with the units the block parser builds.
    """
    spans = []
    k = first
    limit = last + 1
    while k <= last:
        if not pre[k].strip():
            k += 1
            continue
        e = _stmt_end(pre, k, limit)
        spans.append((k, e))
        k = e + 1
    return spans


def _stmt_lines(pre, first, last):
    n = 0
    for (k, _e) in _stmt_spans(pre, first, last):
        s = _code(pre[k])
        if not s or s in ("{", "}", "else", "do") or s.startswith("}"):
            continue
        n += 1
    return n


def _returns_in(pre, first, last):
    out = []
    for (k, e) in _stmt_spans(pre, first, last):
        text = " ".join(_code(pre[x]) for x in range(k, e + 1))
        m = _RETURN_RE.match(text)
        if m:
            out.append(m.group(1).strip())
    return out


# --- hotness -----------------------------------------------------------------

def _hot_reasons(pre, first, last, step, n_locals):
    reasons = []
    n_stmts = _stmt_lines(pre, first, last)
    if n_stmts >= HOT_LINES:
        reasons.append("%d statements" % n_stmts)
    deepest = 0
    for k in range(first, last + 1):
        if pre[k].strip():
            deepest = max(deepest, _indent(pre[k]))
    levels = deepest // step if step else 0
    if levels >= INDENT_LIMIT:
        reasons.append("%d nesting levels" % levels)
    if n_locals >= HOT_LOCALS:
        reasons.append("%d locals" % n_locals)
    n_ret = len(_returns_in(pre, first, last))
    if n_ret >= HOT_RETURNS:
        reasons.append("%d returns" % n_ret)
    return reasons


# --- constructors -------------------------------------------------------------

_CTOR_MSVC_PREFIX = "??0"


def _is_constructor(origin, func=None):
    """True when ``origin`` (``Class::Member``) names a constructor.

    Hex-Rays prints the class twice for a constructor
    (``CFoo *__thiscall CFoo::CFoo(...)``) and a destructor as ``CFoo::~CFoo``,
    so a constructor is recognised by the last two qualified components being
    equal.  When the header carries no qualification, the MSVC mangling of a
    constructor (``??0<Class>@@...``) answers the same question.
    """
    parts = [p for p in (origin or "").split("::") if p]
    if len(parts) >= 2 and parts[-1] == parts[-2] and \
            not parts[-1].startswith("~"):
        return True
    ea = int(getattr(func, "entry_ea", 0) or 0) if func is not None else 0
    if not ea:
        return False
    try:
        import ida_name
        mangled = ida_name.get_name(ea) or ""
    except Exception:
        return False
    return mangled.startswith(_CTOR_MSVC_PREFIX)


def _logic_units(blocks):
    """True when any parsed unit is a conditional or a loop."""
    for units, _ind in blocks:
        for u in units:
            if u.kind in ("if", "else", "loop", "switch", "do"):
                return True
    return False


def _run_has_logic(pre, first, last):
    """True when the run ``[first, last]`` holds a conditional or a loop."""
    for k in range(first, last + 1):
        if _keyword(_code(pre[k])) is not None:
            return True
    return False


# --- candidates --------------------------------------------------------------

class _Cand(object):
    __slots__ = ("first", "last", "stmts", "indent", "params", "args",
                 "moved", "status", "ret_type", "call_ret", "tier", "actions",
                 "renames", "arm_indent", "body_tail")

    def __init__(self):
        self.first = self.last = self.stmts = self.indent = 0
        self.params = []
        self.args = []
        self.moved = []          # (atype, name, arr) declarations to move in
        self.status = False      # helper returns an int status code
        self.ret_type = "void"
        self.call_ret = False
        self.tier = 2
        self.actions = []        # ("goto", label) / ("return", text) / ("break", None)
        self.arm_indent = None   # body indent of the ``case`` arm a run came from
        self.body_tail = False   # the run ends the caller's body, so status 0 falls off it
        self.renames = {}        # parameter name -> legal name inside the helper


def _val_decl(atype, name):
    return atype + name if atype.endswith("*") else "%s %s" % (atype, name)


def _ref_decl(atype, name):
    return atype + "&" + name if atype.endswith("*") else "%s &%s" % (atype, name)


def _arr_ref_decl(atype, name, arr):
    inner = arr.strip("[]").strip()
    base = atype[:-1].strip() if atype.endswith("*") else atype
    if atype.endswith("*"):
        return "%s *(&%s)[%s]" % (base, name, inner)
    return "%s (&%s)[%s]" % (atype, name, inner)


_BREAK_STMT_RE = re.compile(r"^break\s*;\s*$")


def _delta_steps(pre):
    """Every ``v = base - N;`` step that a same-level ``v == 0`` / ``v != 0``
    guard follows, as a dict, in line order.

    The compiler turns a ``switch`` whose case values are scattered into such a
    ladder: one ``sub`` per case, followed by a single equality test on the
    difference.  The recorded ``sub`` is the delta the step subtracts.
    """
    n = len(pre)
    out = []
    for k in range(n):
        m = _DELTA_ASSIGN_RE.match(_code(pre[k]))
        if not m:
            continue
        var, base, sub = m.group(1), m.group(2), int(m.group(3))
        j = _next_ne(pre, k + 1, n)
        if j is None or _indent(pre[j]) != _indent(pre[k]):
            continue
        g = _INT_EQ_RE.match(_code(pre[j]))
        pol = "=="
        if g is None:
            g = _INT_NE_RE.match(_code(pre[j]))
            pol = "!="
        if g is None or g.group(1) != var:
            continue
        out.append({"k": k, "var": var, "base": base, "sub": sub,
                    "g": j, "pol": pol, "off": int(g.group(2)),
                    "ind": _indent(pre[k])})
    return out


def _delta_chains(pre):
    """Walk of ``_delta_steps`` per ladder, in line order.

    A step links to the next one whose base operand is this step's own
    variable, so a chain starts at a step no earlier step feeds and runs while
    each ``sub`` consumes the previous difference.  Each walk is a list of
    ``(step, value)``, the value being the running delta sum plus the constant
    the guard tests.  A single unlinked step is not a ladder and is dropped.
    """
    steps = _delta_steps(pre)
    if len(steps) < 2:
        return []
    out = []
    for s0 in steps:
        if any(o is not s0 and o["k"] < s0["k"] and s0["base"] == o["var"]
               for o in steps):
            continue
        cur, acc, seq, seen = s0, 0, [], set()
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            acc += cur["sub"]
            seq.append((cur, acc + cur["off"]))
            nxt = None
            for o in steps:
                if o is cur or o["k"] <= cur["g"]:
                    continue
                if o["base"] == cur["var"]:
                    nxt = o
                    break
            cur = nxt
        if len(seq) >= 2:
            out.append(seq)
    return out


def _guard_branch(pre, g):
    """``(body_first, body_last, braced, close, tail)`` of the branch an
    ``if`` guard at line ``g`` opens, or None when there is none.

    ``tail`` is the last line the branch occupies: the closing brace of a
    braced branch, or the last line of an unbraced statement.  Sizing an
    unbraced body through ``_parse_unit`` is what keeps a nested ``if`` / loop
    whole; ``_stmt_end`` alone stops at its header.
    """
    n = len(pre)
    gi = _indent(pre[g])
    b = _next_ne(pre, g + 1, n)
    if b is None:
        return None
    if _code(pre[b]) == "{" and _indent(pre[b]) == gi:
        close = _find_close(pre, b, n, gi)
        if close is None:
            return None
        return b + 1, close - 1, True, close, close
    if _indent(pre[b]) <= gi:
        return None
    u = _parse_unit(pre, b, n, gi)
    return b, u.end, False, None, u.end


def _trim(pre, b1, b2):
    """Shrink ``b1..b2`` past blank lines, both ends included."""
    while b1 is not None and b2 is not None and b1 <= b2 and not pre[b1].strip():
        b1 += 1
    while b1 is not None and b2 is not None and b1 <= b2 and not pre[b2].strip():
        b2 -= 1
    if b1 is None or b2 is None or b1 > b2:
        return None, None
    return b1, b2


def _delta_arms(pre, seq):
    """One arm per ladder step: ``(value, guard_line, arm_first, arm_last)``.

    An ``== 0`` step owns the branch its guard opens.  A ``!= 0`` step is the
    else of everything that is left, which the compiler writes either as an
    explicit ``else`` block or as the statements that fall out after the
    guard's own branch; the residual arm therefore ends before the next ladder
    step, a closing brace or an ``else``.
    """
    n = len(pre)
    out = []
    for (st, val) in seq:
        g = st["g"]
        gi = _indent(pre[g])
        br = _guard_branch(pre, g)
        if br is None:
            continue
        b1, b2, _braced, _close, tail = br
        if st["pol"] == "!=":
            e = _next_ne(pre, tail + 1, n)
            if e is not None and _indent(pre[e]) == gi and \
                    _code(pre[e]).startswith("else"):
                eb = _next_ne(pre, e + 1, n)
                if eb is None:
                    continue
                if _indent(pre[eb]) == gi and _code(pre[eb]) == "{":
                    ec = _find_close(pre, eb, n, gi)
                    if ec is None:
                        continue
                    b1, b2 = eb + 1, ec - 1
                else:
                    b1, b2 = eb, _parse_unit(pre, eb, n, gi).end
            else:
                fo = _next_ne(pre, tail + 1, n)
                if fo is None or _indent(pre[fo]) != gi:
                    continue
                c = _code(pre[fo])
                if c.startswith("}") or _DELTA_ASSIGN_RE.match(c):
                    continue
                b1 = fo
                b2 = _parse_unit(pre, fo, n, gi).end
                while True:
                    nx = _next_ne(pre, b2 + 1, n)
                    if nx is None or _indent(pre[nx]) != gi:
                        break
                    c = _code(pre[nx])
                    if _DELTA_ASSIGN_RE.match(c) or c.startswith(("}", "else")):
                        break
                    b2 = _parse_unit(pre, nx, n, gi).end
        b1, b2 = _trim(pre, b1, b2)
        if b1 is None:
            continue
        out.append((val, g, b1, b2))
    return out


def _delta_groups(pre):
    """The arms of every scattered ``switch`` in ``pre``.

    Returns ``(first_guard, label_indent, last_line, last_line, arms)`` entries
    in the shape ``_case_groups`` uses, each arm being
    ``(value, guard_line, body_first, body_last)``.  ``label_indent`` is the
    indent of the ladder's first step: the arms hang off the text the ladder
    occupies, not off a ``switch`` brace, so ``last_line`` stands for the close
    both bounds are compared against.
    """
    out = []
    for seq in _delta_chains(pre):
        arms = _delta_arms(pre, seq)
        if len(arms) < 2:
            continue
        out.append((arms[0][1], seq[0][0]["ind"], arms[-1][3], arms[-1][3],
                    arms))
    return out


def _lit_value(txt):
    """The integer an equality guard compares against, or None.

    The literal arrives with whatever the decompiler printed (``181``,
    ``0x1F``, ``138u``, ``-3``); the sign and the suffix are peeled off by
    hand because ``int()`` accepts neither a ``u``/``l`` tail nor a leading
    ``-`` on its own when the base is explicit.
    """
    neg = txt.startswith("-")
    if neg:
        txt = txt[1:]
    while txt and txt[-1] in "uUlL":
        txt = txt[:-1]
    try:
        val = int(txt, 0)
    except ValueError:
        return None
    return -val if neg else val


def _lit_groups(pre):
    """The arms of every individually-tested dispatch in ``pre``.

    A scattered ``switch`` whose values the compiler did not lay out as a
    subtraction ladder leaves one equality test per case value, all on the
    same expression.  Guards are grouped by that expression and walked in
    source order, each guard owning the branch it opens; a guard that sits
    inside an arm already claimed (a nested test on the same value) is
    skipped.

    Returns entries in the shape ``_delta_groups`` uses: ``(key, first_guard,
    label_indent, last_tail, arms)`` with each arm being ``(value, guard,
    first, last)``.  A group needs at least two arms on at least two distinct
    values, one of them non-zero: a lone comparison is not a dispatch, and a
    run of ``== 0`` tests is a boolean sequence rather than a switch.
    """
    n = len(pre)
    skip = set()
    for st in _delta_steps(pre):
        skip.add(st["var"])
    for k in range(n):
        m = _DELTA_ASSIGN_RE.match(_code(pre[k]))
        if m:
            skip.add(m.group(1))
    buckets = {}
    for k in range(n):
        m = _LIT_COND_RE.match(_code(pre[k]))
        if m is None or m.group(2) != "==":
            continue
        key = " ".join(m.group(1).split())
        if key in skip:
            continue
        # A compound expression is not a key: the arms of one dispatch all
        # test the very same value, and ``x == 1 && y`` belongs to a boolean.
        if any(tok in key for tok in _LIT_KEY_TOKENS):
            continue
        val = _lit_value(m.group(3))
        if val is None:
            continue
        buckets.setdefault(key, []).append((k, val))
    out = []
    for key, guards in sorted(buckets.items(), key=lambda kv: kv[1][0][0]):
        arms = []
        tail = -1
        for (g, val) in guards:
            if g <= tail:
                continue
            br = _guard_branch(pre, g)
            if br is None:
                continue
            b1, b2 = _trim(pre, br[0], br[1])
            if b1 is None or b2 is None:
                continue
            arms.append((val, g, b1, b2))
            tail = br[4]
        if len(arms) < 2:
            continue
        values = set(a[0] for a in arms)
        if len(values) < 2 or len(values - {0}) < 2:
            continue
        out.append((arms[0][1], _indent(pre[arms[0][1]]),
                    arms[-1][3], arms[-1][3], arms))
    return out


def _case_groups(pre):
    """The ``case`` arms of every ``switch`` in ``pre``.

    Returns ``(switch_line, label_indent, brace, close, arms)`` entries, each
    arm being ``(first_label, last_label, body_first, body_last)``.  An arm
    runs from the line after its label run to the line before the next label
    at the same indent, blank lines trimmed; consecutive labels with nothing
    between them share one arm.  Hex-Rays keeps a ``case`` label at the
    ``switch`` body indent, so the arm body sits two columns deeper than the
    label: the arm's indent is taken from the label indent, never from its
    first line, which may be a label the decompiler left at column zero.
    """
    n = len(pre)
    out = []
    for k in range(n):
        if _keyword(_code(pre[k])) != "switch":
            continue
        si = _indent(pre[k])
        head_end = _stmt_end(pre, k, n)
        brace = _next_ne(pre, head_end + 1, n)
        if brace is None or _indent(pre[brace]) != si:
            continue
        if not pre[brace].strip().startswith("{"):
            continue
        close = _find_close(pre, brace, n, si)
        if close is None:
            continue
        labels = []
        for j in range(brace + 1, close):
            code = _code(pre[j])
            if code and _SWITCH_LABEL_RE.match(code):
                labels.append((j, _indent(pre[j])))
        if not labels:
            continue
        li = min(ind for (_j, ind) in labels)
        labels = [j for (j, ind) in labels if ind == li]
        runs = []
        for j in labels:
            if runs and _next_ne(pre, runs[-1][-1] + 1, j) is None:
                runs[-1].append(j)
            else:
                runs.append([j])
        arms = []
        for q, run in enumerate(runs):
            stop = runs[q + 1][0] if q + 1 < len(runs) else close
            bf = _next_ne(pre, run[-1] + 1, stop)
            if bf is None:
                continue
            bl = stop - 1
            while bl > bf and not pre[bl].strip():
                bl -= 1
            arms.append((run[0], run[-1], bf, bl))
        out.append((k, li, brace, close, arms))
    return out


class _Index(object):
    """Per-body facts about the locals, computed once per split attempt."""

    def __init__(self, pre, decl_items, arg_items, body_first, body_last,
                 all_loops, all_switches, unreadable=(), case_groups=(),
                 ladder_groups=(), lit_lines=()):
        self.decls = decl_items
        self.args = arg_items
        self.all_loops = all_loops
        self.all_switches = all_switches
        self.case_groups = case_groups
        # The ``switch`` line of every group that came from ``_delta_groups``
        # instead of printed ``case`` labels.  Such a group has no label column
        # and its arms each sit at their own indent.
        self.ladder_groups = set(ladder_groups)
        # The first equality guard of every ``_lit_groups`` group: like a
        # ladder, such a group has no label column and each arm sits at the
        # indent of its own body, so both are "arm-owned indents".
        self.lit_lines = set(lit_lines)
        self.arm_owned = self.ladder_groups | self.lit_lines
        self.arm = None           # (arm indent, first, last) of the arm body
        self.arm_loops = ()       # loops and switches inside that arm
        self.arm_switches = ()
        self.unreadable = set(unreadable)
        self.words = {}           # name -> list of (line, token kind)
        self.uses = {}            # name -> sorted list of line indices
        self.written = {}         # name -> sorted list of line indices that store
        for (line_idx, atype, name, arr) in decl_items:
            self.words[name] = []
            self.written[name] = []
            self.uses[name] = []
        for (atype, name) in arg_items:
            self.words.setdefault(name, [])
            self.written.setdefault(name, [])
            self.uses.setdefault(name, [])
        for name in self.unreadable:
            self.words.setdefault(name, [])
            self.written.setdefault(name, [])
            self.uses.setdefault(name, [])
        names = set(self.words)
        for k in range(body_first, body_last):
            code = _code(pre[k])
            if not code:
                continue
            for m in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", code):
                w = m.group(0)
                if w not in names:
                    continue
                before = code[:m.start()].rstrip()
                if before.endswith(".") or before.endswith("->"):
                    continue          # a member, not the local of that name
                self.uses[w].append(k)
                if _written(code, w):
                    self.written[w].append(k)
        self.body_first = body_first
        self.body_last = body_last
        # Label names that a ``goto`` can land on: definition lines and the lines
        # that jump to them.  ``case``/``default`` lines are not labels a ``goto``
        # targets, so they are left out even though they end in a colon.
        self.label_defs = {}
        self.label_refs = {}
        # ---- per-line facts the candidate search re-asks for every run ----
        # A run of units is built and rejected thousands of times, and each
        # acceptance test below walks its lines.  The line-level predicates do
        # not depend on the run, so they are settled once here: the search
        # then only has to ask which lines carry the feature.
        # All four are built in line order, so a range query is a bisection.
        self.cond_returns = []      # a ``return`` that is not a whole stmt
        self.goto_at = {}           # line -> the label its ``goto`` names
        self.bad_goto = []          # a goto form the pass cannot rewrite
        self.bad_ret = []           # a ``return`` of a compound expression
        self.ret_at = {}            # line -> the expression ``return`` yields
        self.break_lines = []       # a line starting ``break`` / ``continue``
        self.case_lines = []        # a line carrying ``case`` / ``default``
        self.label_at = {}          # line index -> the plain label it defines
        self.label_lines = []       # the lines in ``label_at``, in order
        self.tokens = {}            # line index -> its identifiers (tuple)
        for k in range(body_first, body_last):
            code = _code(pre[k])
            if not code:
                continue
            if _BREAK_RE.match(code):
                self.break_lines.append(k)
            if _SWITCH_LABEL_RE.match(code):
                self.case_lines.append(k)
            elif _LABEL_RE.match(code):
                name = code.split(":", 1)[0]
                self.label_at[k] = name
                self.label_lines.append(k)
                self.label_defs.setdefault(name, []).append(k)
            for m in _GOTO_RE.finditer(code):
                self.label_refs.setdefault(m.group(1), []).append(k)
            if "return" in code and _RETURN_WORD_RE.search(code) \
                    and not _RETURN_RE.match(code):
                self.cond_returns.append(k)
            m = _GOTO_STMT_RE.match(code)
            label = m.group(1) if m else None
            if label is None:
                m = _COND_GOTO_RE.match(code)
                if m:
                    label = m.group(2)
            if label is not None:
                self.goto_at[k] = label       # a form the pass can rewrite
            elif _GOTO_RE.search(code):
                self.bad_goto.append(k)       # a goto form it cannot
            else:
                m = _RETURN_RE.match(code)
                if m:
                    expr = m.group(1).strip()
                    # A literal or a bare identifier is handed back to the
                    # caller as a status the caller turns into the same
                    # ``return <expr>;``.  A compound expression is left in
                    # place: the caller may no longer carry the names it
                    # needs, and the run then stays in the caller.
                    if expr and not _LITERAL_RE.match(expr) \
                            and not _IDENT_RE.fullmatch(expr):
                        self.bad_ret.append(k)
                    else:
                        self.ret_at[k] = expr
        self.action_src = sorted(self.goto_at.keys() | self.ret_at.keys())
        # A candidate asks, for every local and argument, whether it is used
        # (or written) anywhere in its line range.  Bisection answers that in
        # ``O(log n)`` with a Python-level call each time; the same data as one
        # bit per line is a mask, and the whole question becomes one integer
        # ``&`` against the range's own mask.  The masks are confined to the
        # body, so a bit outside the range is a genuine use outside it.
        self.use_bits = {}
        self.write_bits = {}
        # ``sizeof`` of an array local does not survive a reference parameter,
        # so a run carrying one is rejected.  The test reads the run as one
        # text because the pattern's ``\s*`` may cross a line break, and
        # joining the run for every candidate is what that costs.  The body is
        # joined once here instead and every match of each array local is
        # recorded as the lines it spans, so a run only asks whether one of
        # those spans lies wholly inside it.
        self.sizeof_spans = {}
        array_names = set()
        for (line_idx, atype, name, arr) in decl_items:
            if arr:
                array_names.add(name)
        if array_names:
            offs = []
            off = 0
            for k in range(body_first, body_last):
                offs.append(off)
                off += len(_code(pre[k])) + 1
            if off:
                body_text = "\n".join(_code(pre[k])
                                       for k in range(body_first, body_last))
                pats = {}
                for name in array_names:
                    pats[name] = re.compile(
                        r"\bsizeof\s*\(\s*" + re.escape(name) + r"\b")
                spans = {}
                for name in array_names:
                    spans[name] = []
                for m in re.finditer(r"\bsizeof", body_text):
                    pos = m.start()
                    start_line = body_first + bisect.bisect_right(offs, pos) - 1
                    for name, pat in pats.items():
                        hit = pat.match(body_text, pos)
                        if hit:
                            end_line = (body_first +
                                        bisect.bisect_right(
                                            offs, hit.end() - 1) - 1)
                            spans[name].append((start_line, end_line))
                self.sizeof_spans = spans
        for name, lines in self.uses.items():
            m = 0
            for k in lines:
                m |= 1 << k
            self.use_bits[name] = m
        for name, lines in self.written.items():
            m = 0
            for k in lines:
                m |= 1 << k
            self.write_bits[name] = m
        # The parameter loop below asks the same three questions of every
        # declaration in every candidate, so the answer is settled once here:
        # each entry is (type, name, array rank, use mask, write mask, scalar).
        self.decl_facts = [
            (atype, name, arr,
             self.use_bits.get(name, 0), self.write_bits.get(name, 0),
             _is_scalar_type(atype))
            for (line_idx, atype, name, arr) in decl_items]
        self.arg_facts = [
            (atype, name, self.use_bits.get(name, 0),
             self.write_bits.get(name, 0), _is_scalar_type(atype))
            for (atype, name) in arg_items]

    def action_lines(self, first, last):
        """The lines in ``first..last`` that carry an action, in line order."""
        i = bisect.bisect_left(self.action_src, first)
        out = []
        while i < len(self.action_src) and self.action_src[i] <= last:
            out.append(self.action_src[i])
            i += 1
        return out

    def tokens_in(self, first, last, pre):
        """The identifiers written on lines ``first..last``, as one set."""
        out = set()
        for k in range(first, last + 1):
            got = self.tokens.get(k)
            if got is None:
                got = _IDENT_RE.findall(_code(pre[k]))
                self.tokens[k] = got
            out.update(got)
        return out

    def lines_in(self, seq, first, last):
        """The entries of the sorted ``seq`` lying in ``first..last``."""
        i = bisect.bisect_left(seq, first)
        n = len(seq)
        while i < n and seq[i] <= last:
            yield seq[i]
            i += 1

    def any_in(self, seq, first, last):
        """True when the sorted ``seq`` holds a line in ``first..last``."""
        i = bisect.bisect_left(seq, first)
        return i < len(seq) and seq[i] <= last

    def window(self, first, last):
        """The mask of the lines ``first..last`` inclusive."""
        return ((1 << (last - first + 1)) - 1) << first

def _build(pre, units, s, e, stmts, is_top, n_units, index, func_ret):
    """Build a candidate from ``units[s..e]``, or None when not extractable."""
    first = units[s].head
    last = units[e].end

    # A local whose declaration the pass cannot type (a function-pointer
    # local) can neither become a parameter nor travel with the run: a run
    # that touches one stays in the caller.
    win = index.window(first, last)
    for name in index.unreadable:
        if index.use_bits.get(name, 0) & win:
            return None

    # A label may travel with the extracted run when no ``goto`` outside the
    # run targets it: the helper body carries the label text along, and gotos to
    # it from inside the run stay plain ``goto`` statements inside the helper.
    # A label some outside goto needs has to stay behind in the caller.
    for k in index.lines_in(index.label_lines, first, last):
        name = index.label_at[k]
        for r in index.label_refs.get(name, ()):
            if r < first or r > last:
                return None               # an outside goto needs this label
        for r in index.label_defs.get(name, ()):
            if r < first or r > last:
                return None               # defined again outside the run

    has_goto = False
    has_break = False
    has_case = False
    rets = []
    for u in units[s:e + 1]:
        has_goto = has_goto or bool(u.gotos)
        has_break = has_break or u.breaks
        has_case = has_case or u.cases
        rets.extend(u.returns)

    # A ``case``/``default`` label is legal only inside a ``switch`` that the
    # run also carries, so that the helper holds one complete switch.
    if has_case:
        for k in index.lines_in(index.case_lines, first, last):
            ok = False
            switches = (index.arm_switches if index.arm is not None
                        else index.all_switches)
            for (s1, s2) in switches:
                if first <= s1 and s2 <= last and s1 <= k <= s2:
                    ok = True
                    break
            if not ok:
                return None

    # ``_scan_flags`` only records a ``return`` that is a whole statement, so a
    # conditional return has to be caught here: it cannot become a status code.
    if index.any_in(index.cond_returns, first, last):
        return None

    # A ``break``/``continue`` needs a loop or switch the run carries whole.
    # Inside a ``case`` arm run the switch's own ``break;`` is the arm's
    # exit: the switch stays in the caller, so the break becomes a status the
    # caller turns back into that ``break``.  A ``case`` arm sits two columns
    # under its label; an arm of a scattered ladder sits at its own indent and
    # is bounded by the span the ladder occupies, since it has no brace.
    arm_breaks = []
    if has_break:
        loops = index.arm_loops if index.arm is not None else index.all_loops
        for k in index.lines_in(index.break_lines, first, last):
            ok = False
            for (l1, l2) in loops:
                if first <= l1 and l2 <= last and l1 <= k <= l2:
                    ok = True
                    break
            if not ok and index.arm is not None:
                aind, a_lo, a_hi = index.arm
                if _BREAK_STMT_RE.match(_code(pre[k])) \
                        and _indent(pre[k]) == aind \
                        and a_lo <= k <= a_hi:
                    ok = True
                    arm_breaks.append(k)
            if not ok:
                return None
    is_last_run = bool(is_top and e == n_units - 1)
    call_ret = False
    status = False
    ret_type = "void"
    actions = []

    if has_goto or rets or arm_breaks:
        uniform_direct = (
            bool(rets) and is_last_run and not has_goto
            and len(set(rets)) == 1 and rets[0] and func_ret
            and func_ret != "void")
        if uniform_direct:
            ret_type = func_ret
            call_ret = True
        else:
            # The pass has already settled, per line, which lines carry a
            # rewriteable ``goto`` or a ``return`` of a literal or a bare
            # identifier, and which carry a form it cannot express, so the run
            # only has to look at those lines instead of re-reading every line
            # of the range.
            if index.any_in(index.bad_goto, first, last) or \
                    index.any_in(index.bad_ret, first, last):
                return None
            local_labels = set(
                index.label_at[k]
                for k in index.lines_in(index.label_lines, first, last))
            acts_at = {}
            for k in index.action_lines(first, last):
                label = index.goto_at.get(k)
                if label is not None:
                    # A jump to a label the run carries stays a plain ``goto``
                    # inside the helper; only a jump out becomes a status.
                    if label in local_labels:
                        continue
                    act = ("goto", label)
                else:
                    act = ("return", index.ret_at[k])
                acts_at[k] = act
            for k in arm_breaks:
                if k not in acts_at:
                    acts_at[k] = ("break", None)
            for k in sorted(acts_at):
                act = acts_at[k]
                if act not in actions:
                    actions.append(act)
            if actions:
                status = True
                ret_type = "int"
            elif not has_goto:
                return None

    # ---- parameters and moved declarations ------------------------------
    params, args, moved = [], [], []
    for (atype, name, arr, bits, wbits, scalar) in index.decl_facts:
        if not bits & win:
            continue
        if bits & ~win == 0:
            moved.append((atype, name, arr))
            continue
        if arr:
            # ``sizeof`` of the whole array does not survive as a reference,
            # so such a run stays in the caller.
            for (s_line, e_line) in index.sizeof_spans.get(name, ()):
                if first <= s_line and e_line <= last:
                    return None
            params.append(_arr_ref_decl(atype, name, arr))
            args.append(name)
        elif wbits & win or not scalar:
            params.append(_ref_decl(atype, name))
            args.append(name)
        else:
            params.append(_val_decl(atype, name))
            args.append(name)

    for (atype, name, bits, wbits, scalar) in index.arg_facts:
        if not bits & win:
            continue
        if wbits & win or not scalar:
            params.append(_ref_decl(atype, name))
        else:
            params.append(_val_decl(atype, name))
        args.append(name)

    # ---- parameter names the helper cannot spell -------------------------
    # Hex-Rays writes the ``this`` pointer of a ``__thiscall`` function as a
    # parameter named ``this``.  A free helper has no such keyword, so the
    # parameter is renamed inside the helper only: the call site still passes
    # the caller's own name.  A name already used anywhere in the run is
    # skipped, so an existing ``this_`` is never clobbered.
    renames = {}
    if any(name in _CXX_KEYWORDS for name in args):
        taken = index.tokens_in(first, last, pre)
        taken.update(args)
        for i, name in enumerate(args):
            if name not in _CXX_KEYWORDS:
                continue
            new = _param_name(name, taken)
            taken.add(new)
            renames[name] = new
            params[i] = _rename_ident(params[i], name, new)

    if len(params) > MAX_PARAMS:
        return None

    c = _Cand()
    c.renames = renames
    c.first, c.last, c.stmts = first, last, stmts
    c.indent = _indent(pre[first])
    c.params, c.args, c.moved = params, args, moved
    c.status, c.ret_type, c.call_ret = status, ret_type, call_ret
    # A status helper reports 0 for "carry on after the run".  When the run is
    # the last unit of the caller's body there is nothing after it, so that
    # outcome leaves the caller through its closing brace and a non-void caller
    # would fall off the end of the function.  The tail the caller needs is
    # settled here, where the caller's own return type is known.
    if status and is_last_run and func_ret and func_ret != "void":
        c.body_tail = "return 0;"
    c.actions = actions
    c.tier = 0 if len(params) <= SOFT_PARAMS else (
        1 if len(params) <= SOFT_PARAMS * 2 else 2)
    return c

# --- calmness ---------------------------------------------------------------

def _brace_depths(pre):
    """Per-line brace depth of the printed body.

    Returns ``(before, peak)``: ``before[k]`` is the depth in force when line
    ``k`` starts, ``peak[k]`` the deepest depth reached while scanning it, so
    that a run's own nesting is ``max(peak[first..last]) - before[first]``.
    Counting braces over the whole line would misread ``} else {`` as a net
    loss, hence the character scan.
    """
    before = []
    peak = []
    depth = 0
    for line in pre:
        code = _code(line)
        before.append(depth)
        cur = depth
        top = depth
        for ch in code:
            if ch == "{":
                cur += 1
                if cur > top:
                    top = cur
            elif ch == "}":
                cur -= 1
        peak.append(top)
        depth = cur
    return before, peak


def _stmt_index(pre):
    """Prefix tables of the statement and ``return`` counts of every range.

    The candidate search asks for these two counts over tens of thousands of
    overlapping ranges, so they are counted once here: entry ``i`` holds how
    many statements (resp. returns) begin at or before line ``i``, and a range
    is then two subtractions.  Statement starts and the ``return`` test follow
    :func:`_stmt_spans`, so the counts agree with the range timings.
    """
    n = len(pre)
    stmts = [0] * (n + 1)
    rets = [0] * (n + 1)
    k = 0
    while k < n:
        if not pre[k].strip():
            stmts[k + 1] = stmts[k]
            rets[k + 1] = rets[k]
            k += 1
            continue
        e = _stmt_end(pre, k, n)
        code = _code(pre[k])
        add = 0 if (not code or code in ("{", "}", "else", "do")
                    or code.startswith("}")) else 1
        text = " ".join(_code(pre[x]) for x in range(k, e + 1))
        radd = 1 if _RETURN_RE.match(text) else 0
        base_s = stmts[k]
        base_r = rets[k]
        for x in range(k, e + 1):
            stmts[x + 1] = base_s + add
            rets[x + 1] = base_r + radd
        k = e + 1
    return stmts, rets


def _calm(pre, cand, depths=None, counts=None):
    """True when ``cand`` on its own is simple enough to become a helper.

    The run is judged on what the helper would look like: statement count
    against ``HOT_LINES``, its own brace nesting (not the caller's) against
    ``INDENT_LIMIT`` and its exit count against ``HOT_RETURNS``.  A run that
    fails any of these is not worth extracting, however small its parameter
    list is.
    """
    before, peak = _brace_depths(pre) if depths is None else depths
    stmts, rets = _stmt_index(pre) if counts is None else counts
    first, last = cand.first, cand.last
    own = max(peak[first:last + 1]) - before[first] if first <= last else 0
    if own >= INDENT_LIMIT:
        return False
    if stmts[last + 1] - stmts[first] >= HOT_LINES:
        return False
    if rets[last + 1] - rets[first] >= HOT_RETURNS:
        return False
    return True



def _candidates(pre, blocks, top_units, index, decl_items, arg_items, func_ret):
    top_first = top_units[0].head if top_units else -1
    top_last = top_units[-1].end if top_units else -1

    total = sum(_stmt_lines(pre, u.head, u.end) for u in top_units)
    min_keep = max(MIN_KEEP_STMTS, int(KEEP_FRACTION * total + 0.999))

    #: ``_stmt_lines`` walks the unit's lines, so it is measured once per
    #: unit: the run loop below adds it up O(n^2) times.
    counts = {}
    for units, _ind in blocks:
        for u in units:
            key = (u.head, u.end)
            if key not in counts:
                counts[key] = _stmt_lines(pre, u.head, u.end)

    out = []
    for units, _ind in blocks:
        is_top = (units[0].head == top_first and units[-1].end == top_last)
        n = len(units)
        ucount = [counts[(u.head, u.end)] for u in units]
        for s in range(n):
            if units[s].kind == "label":
                continue
            stmts = 0
            for e in range(s, n):
                stmts += ucount[e]
                if stmts > MAX_EXTRACT_STMTS:
                    break
                if stmts < MIN_EXTRACT_STMTS:
                    continue
                if units[e].kind == "label":
                    break
                if is_top and s == 0 and e == n - 1:
                    continue
                if total - stmts < min_keep:
                    continue          # would leave the caller a wrapper
                c = _build(pre, units, s, e, stmts, is_top, n, index, func_ret)
                if c is not None:
                    out.append(c)
    # Only runs that a reader can take in at a glance qualify: a candidate
    # that is itself hot (long, deeply nested or full of exits) would just
    # move the problem into a helper.  When nothing calm is left the pass
    # stops rather than create such a helper.
    depths = _brace_depths(pre)
    counts = _stmt_index(pre)
    out = [c for c in out if _calm(pre, c, depths, counts)]
    out.sort(key=lambda c: (c.tier, -c.stmts, c.first))
    return out

# --- emission ----------------------------------------------------------------

def _next_index(lines, base):
    used = set()
    pat = re.compile(re.escape(base) + r"_part(\d+)\b")
    for line in lines:
        if not line:
            continue
        for m in pat.finditer(ida_lines.tag_remove(line)):
            used.add(int(m.group(1)))
    i = 1
    while i in used:
        i += 1
    return i


def _summary(pre, first, last, cand):
    out = []
    if cand.actions:
        parts = []
        for n, (kind, what) in enumerate(cand.actions, 1):
            if kind == "goto":
                parts.append("%d = goto %s" % (n, what))
            elif kind == "break":
                parts.append("%d = break" % n)
            elif what:
                parts.append("%d = return %s" % (n, what))
            else:
                parts.append("%d = return" % n)
        out.append("status: 0 = continue, " + ", ".join(parts))
    calls = []
    for k in range(first, last + 1):
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(",
                             _code(pre[k])):
            name = m.group(1)
            if name in ("if", "while", "for", "switch", "return", "sizeof",
                        "do", "else"):
                continue
            if name not in calls:
                calls.append(name)
    if calls:
        out.append("calls: " + ", ".join(calls[:14]))
    if not out:
        out.append("%d statements" % _stmt_lines(pre, first, last))
    return out


def _arm_candidates(pre, index, func_ret):
    """One candidate per arm of every ``switch`` in the body.

    A switch arm is a run the caller cannot otherwise cut: every arm of a
    printed switch starts at a ``case`` label, and a label run is what the
    ordinary search refuses to split across.  The switch itself stays in the
    caller, so the arm leaves by a status the caller turns back into the same
    ``break``/``goto``/``return``.

    An arm is admitted only when its whole body parses as one block of its own,
    it is neither empty nor too large, and no ``goto`` inside it targets a
    label defined in a *sibling* arm: two arms a jump apart are one control
    flow, and cutting one out would leave that jump crossing a case boundary.

    A scattered switch has no ``case`` labels at all: its arms come from
    ``_delta_groups`` as ``(value, guard, first, last)``, each sitting at the
    indent of its own first line, and the labels a ``goto`` must not cross are
    those defined anywhere in the span the ladder occupies.
    """
    cands = []
    depths = None
    counts = None
    for (sw, li, brace, close, arms) in index.case_groups:
        if not (index.body_first <= sw < index.body_last):
            continue
        ladder = sw in index.arm_owned
        for (lf, ll, b1, b2) in arms:
            indent = _indent(pre[b1]) if ladder else li + 2
            ab = []
            _collect_blocks(pre, b1, b2 + 1, indent, ab)
            if not ab:
                continue
            units = ab[0][0]
            if not units or units[0].head != b1 or units[-1].end != b2:
                continue
            stmts = _stmt_lines(pre, b1, b2)
            if stmts < MIN_EXTRACT_STMTS or stmts > MAX_EXTRACT_STMTS:
                continue
            # A jump must not cross the arm's boundary in either direction.  A
            # ``goto`` inside the arm that lands on a label the switch (or the
            # ladder) defines outside it would escape the helper, and a ``goto``
            # outside the arm that lands on a label the arm itself defines would
            # be left pointing at a label that moved into the helper.  A jump
            # wholly inside the arm, or wholly outside it, is unaffected.
            lo, hi = (sw, close) if ladder else (brace, close)
            escape = False
            for name, defs in index.label_defs.items():
                inside = [d for d in defs if b1 <= d <= b2]
                outside = [d for d in defs
                           if lo <= d <= hi and not (b1 <= d <= b2)]
                refs = index.label_refs.get(name, ())
                in_refs = [k for k in refs if b1 <= k <= b2]
                out_refs = [k for k in refs if not (b1 <= k <= b2)]
                if (in_refs and outside) or (inside and out_refs):
                    escape = True
                    break
            if escape:
                continue
            loops = []
            switches = []
            for us, _ind in ab:
                for u in us:
                    if u.is_loop_or_switch():
                        loops.append((u.head, u.end))
                    if u.kind == "switch":
                        switches.append((u.head, u.end))
            index.arm = (indent, b1, b2)
            index.arm_loops = loops
            index.arm_switches = switches
            try:
                c = _build(pre, units, 0, len(units) - 1, stmts, False,
                           len(units), index, func_ret)
            finally:
                index.arm = None
                index.arm_loops = ()
                index.arm_switches = ()
            if c is None:
                continue
            # The arm's own indent is the column its body sits at; a ``case``
            # arm sits two columns under its label, a ladder arm at whatever
            # column the branch the guard opens was printed at.
            c.indent = c.arm_indent = indent
            if depths is None:
                depths = _brace_depths(pre)
                counts = _stmt_index(pre)
            if not _calm(pre, c, depths, counts):
                continue
            cands.append(c)
    cands.sort(key=lambda c: (c.tier, -c.stmts, c.first))
    return cands

def _helper_lines(hname, origin, origin_ea, ret_type, params, locals_text,
                  body, summary):
    out = ["",
           "// %s: split out of %s (0x%08X) by HexRays-CppFormatter." %
           (hname, origin, origin_ea)]
    for line in summary:
        out.append("//   " + line)
    out.append("static %s __cdecl %s(%s)" % (ret_type, hname,
                                          ", ".join(params) if params else "void"))
    out.append("{")
    out.extend(locals_text)
    out.extend(body)
    out.append("}")
    return out


def _action_code(cand, kind, what):
    for n, (k, w) in enumerate(cand.actions, 1):
        if k == kind and w == what:
            return n
    return None


def _rewrite_exits(cand, body_lines, step=None):
    """Replace goto/return lines of a status-mode helper by status returns.

    A ``goto`` to a label the helper itself carries is left alone: only a jump
    out of the run becomes a status code, and a conditional one keeps its test.
    """
    out = []
    for line in body_lines:
        code = _code(line)
        pad = " " * _indent(line)
        m = _GOTO_STMT_RE.match(code)
        if m:
            n = _action_code(cand, "goto", m.group(1))
            if n is not None:
                out.append("%sreturn %d;" % (pad, n))
                continue
            out.append(line)
            continue
        m = _COND_GOTO_RE.match(code)
        if m:
            n = _action_code(cand, "goto", m.group(2))
            if n is not None:
                out.append("%sif ( %s ) return %d;" % (pad, m.group(1), n))
                continue
            out.append(line)
            continue
        m = _RETURN_RE.match(code)
        if m:
            n = _action_code(cand, "return", m.group(1).strip())
            if n is not None:
                out.append("%sreturn %d;" % (pad, n))
                continue
        if step is not None and _BREAK_STMT_RE.match(code) \
                and _indent(line) == step:
            n = _action_code(cand, "break", None)
            if n is not None:
                out.append("%sreturn %d;" % (pad, n))
                continue
        out.append(line)
    return out


def _call_lines(cand, hname, origin):
    pad = " " * cand.indent
    note = pad + "// calls helper %s (split out of %s)" % (hname, origin)
    args = ", ".join(cand.args)
    if cand.call_ret:
        return [note, pad + "return %s(%s);" % (hname, args)]
    if not cand.status:
        return [note, pad + "%s(%s);" % (hname, args)]
    svar = "st_" + hname.rsplit("_", 1)[-1]
    lines = [pad + "int %s = %s(%s);" % (svar, hname, args)]
    for n, (kind, what) in enumerate(cand.actions, 1):
        if kind == "goto":
            lines.append(pad + "if ( %s == %d ) goto %s;" % (svar, n, what))
        elif kind == "break":
            lines.append(pad + "if ( %s == %d ) break;" % (svar, n))
        elif what:
            lines.append(pad + "if ( %s == %d ) return %s;" % (svar, n, what))
        else:
            lines.append(pad + "if ( %s == %d ) return;" % (svar, n))
    # A status of 0 means "carry on after the run".  When the run ended the
    # caller's body there is nothing after it, so that outcome leaves the
    # function through its closing brace.  The caller's own tail return is
    # emitted so a non-void function still returns on every control path.
    if cand.body_tail:
        lines.append(pad + cand.body_tail)
    if cand.arm_indent is None:
        return [note] + lines
    # A ``case`` arm leaves its replacement sitting in the flat scope of the
    # ``switch`` body, directly under its label.  An initialised declaration
    # there is one the next ``case`` label jumps past, which C++ refuses
    # ("cannot jump from switch statement to this case label").  The arm's
    # lines therefore become a compound statement of their own: the ``case``
    # label and the dispatch test stay visible to the switch, while ``st_N``
    # is declared in a block no label can jump into.  The banner goes before
    # the brace so every brace stays balanced inside one helper region.
    inner = " " * (cand.indent + 2)
    return [note, pad + "{"] + [inner + s[len(pad):] for s in lines] + [pad + "}"]


# --- emitted-code verification -----------------------------------------------

def _scan_balance(line, state):
    """Advance ``state`` over one line and report whether it stayed sane.

    ``state`` holds the running brace, paren and bracket depths.  Quotes and a
    ``//`` comment are skipped, so a literal or a comment can neither hide nor
    fake a delimiter.  A depth that goes negative means a close with no
    opener, which is just as broken as an unclosed open.
    """
    depth, paren, brack = state
    if "\x01" in line or "\x02" in line or "\x03" in line or "\x04" in line:
        line = ida_lines.tag_remove(line)
    q = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if q is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "/" and i + 1 < n and line[i + 1] == "/":
            break
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return None
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
            if paren < 0:
                return None
        elif ch == "[":
            brack += 1
        elif ch == "]":
            brack -= 1
            if brack < 0:
                return None
        elif ch == ";" and paren == 0 and brack == 0:
            pass
        i += 1
    return (depth, paren, brack)


def _emitted_balanced(lines):
    """True when every function in ``lines`` closes what it opened.

    Braces must end at zero and never go negative.  Parentheses and brackets
    may span lines, but they must be closed by the time the enclosing function
    ends, so the depth is checked whenever a body closes.
    """
    state = (0, 0, 0)
    for line in lines:
        nxt = _scan_balance(line, state)
        if nxt is None:
            return False
        was, state = state[0], nxt
        if was > 0 and state[0] == 0 and (state[1] or state[2]):
            return False
    return state == (0, 0, 0)


def _emitted_leaks(helper_lines, leaked):
    """Host-local names spelled inside ``helper_lines``, if any.

    A local that stayed in the host is not in scope in a free helper.  The
    candidate already guarantees this through its use ranges; the check is the
    independent confirmation of that guarantee on the text actually emitted.
    """
    if not leaked:
        return ()
    bad = set()
    for line in helper_lines:
        code = _code(line)
        for m in _IDENT_RE.finditer(code):
            w = m.group(0)
            if w not in leaked:
                continue
            before = code[:m.start()].rstrip()
            if before.endswith(".") or before.endswith("->"):
                continue          # a member that happens to share the name
            bad.add(w)
    return tuple(sorted(bad))


def _emitted_orphan_uses(host_lines, moved_names):
    """Names in ``moved_names`` the emitted host still uses, if any.

    The declarations of the moved locals are blanked out of the host, so the
    host body must no longer spell those names: only the host is scanned, the
    helpers appended below it have bodies of their own.  The candidate's use
    ranges are already supposed to guarantee this; the check is the independent
    confirmation of that guarantee on the text actually emitted.  A name the
    host still declares anywhere in its own body is not an orphan, and neither
    is a member that merely shares the name.
    """
    if not moved_names:
        return ()
    open_idx, close_idx = _find_body(host_lines)
    if open_idx < 0:
        return ()
    # Pass 1: the names the host body still declares itself.  A declaration is
    # recognised by the same two parsers the declaration-block scan uses.
    declared = set()
    for k in range(open_idx + 1, close_idx):
        code = _code(host_lines[k])
        if not code:
            continue
        decl = _parse_decl_line(code)
        if decl is not None:
            declared.add(decl[1])
        name = _opaque_decl_name(code)
        if name:
            declared.add(name)
    # Pass 2: every remaining mention of a moved name is a use with no owner.
    bad = set()
    for k in range(open_idx + 1, close_idx):
        code = _code(host_lines[k])
        if not code:
            continue
        decl = _parse_decl_line(code)
        if decl is not None:
            continue                  # the declaration line itself
        if _opaque_decl_name(code):
            continue
        for m in _IDENT_RE.finditer(code):
            w = m.group(0)
            if w not in moved_names or w in declared or w in _NOT_A_USE:
                continue
            before = code[:m.start()].rstrip()
            if before.endswith(".") or before.endswith("->"):
                continue          # a member that happens to share the name
            bad.add(w)
    return tuple(sorted(bad))


# Identifiers that may sit right before a ``(`` without being a use of the
# local: casts, ``sizeof`` and the usual statement keywords.
_NOT_A_USE = frozenset((
    "alignof", "case", "catch", "const_cast", "decltype", "delete", "dynamic_cast",
    "else", "for", "if", "new", "noexcept", "return", "sizeof", "static_cast",
    "switch", "throw", "typeid", "while",
))


def _build_helper(cand, pre, step, fname, origin, func, decl_items, out):
    """The helper text and the call that replaces the run, or None.

    Nothing is written here: the caller verifies the pair and only then
    applies it, so a run whose text does not hold together leaves the host
    untouched.
    """
    body = []
    depths = []           # helper-column indent of each body line, None if blank
    label_at = []         # body indices of labels printed at column 0
    for k in range(cand.first, cand.last + 1):
        line = pre[k]
        if cand.renames:
            renamed = _rename_line(line, cand.renames)
            if renamed != line:
                line = renamed        # a rewritten line is written plain
        cut = min(cand.indent, _indent(line))
        if not line.strip():
            body.append("")
            depths.append(None)
            continue
        text = " " * step + line[cut:]
        src = getattr(line, "src", None)
        body.append(_Line(text, src) if src is not None else text)
        depths.append(_indent(text))
        # Hex-Rays prints a label at column 0, so its own indent says nothing
        # about the block it labels and ``cut`` above leaves it at ``step``.
        if _indent(line) < cand.indent and _LABEL_RE.match(_code(line)) \
                and not _SWITCH_LABEL_RE.match(_code(line)):
            label_at.append(len(body) - 1)
    # Such a label is lined up with the first statement that follows it, so it
    # sits at the depth of the block it opens instead of above it.
    for bi in label_at:
        nxt = next((d for d in depths[bi + 1:] if d is not None), None)
        if nxt is None or nxt == depths[bi]:
            continue
        src = getattr(body[bi], "src", None)
        text = " " * nxt + str(body[bi]).lstrip()
        body[bi] = _Line(text, src) if src is not None else text
        depths[bi] = nxt
    if cand.status:
        body = _rewrite_exits(cand, body, step)

        tail = ""
        for line in reversed(body):
            if _code(line):
                tail = _code(line)
                break
        if not tail.startswith("return"):
            body.append(" " * step + "return 0;")

    locals_text = []
    for (atype, name, arr) in cand.moved:
        locals_text.append(" " * step + _val_decl(atype, name) + arr + ";")
    if locals_text:
        locals_text.append("")

    idx = _next_index(out, fname)
    hname = "%s_part%d" % (fname, idx)
    origin_ea = int(getattr(func, "entry_ea", 0) or 0)
    helper = _helper_lines(hname, origin, origin_ea, cand.ret_type,
                           cand.params, locals_text, body,
                           _summary(pre, cand.first, cand.last, cand))
    return hname, helper, _call_lines(cand, hname, origin)


_PLAIN_DECL_RE = re.compile(
    r"^(?:const\s+|static\s+|volatile\s+)*"
    r"(?:unsigned\s+|signed\s+|struct\s+|union\s+|enum\s+|class\s+)*"
    r"[A-Za-z_]\w*\s*\**\s*[A-Za-z_]\w*\s*(?:\[[^\]]*\])?\s*;\s*$")
_TRIVIAL_RET_RE = re.compile(
    r"^return(?:\s+(?:\d+|0x[0-9A-Fa-f]+|-?\d+|true|false|NULL))?\s*;\s*$")


def _helper_proto(helper):
    """The forward declaration of a helper built by ``_helper_lines``.

    The helper definitions are appended after the host function, so each one
    needs a prototype the host can see first; otherwise the call site reads as
    an undeclared identifier to any C++ front end.  The prototype is the
    helper's own signature line with a semicolon added, which keeps the two in
    step by construction.
    """
    prev = ""
    for line in helper:
        code = _code(line)
        if code == "{":
            return (prev + ";") if prev else None
        if code:
            prev = code
    return None


def _header_first_line(pre, open_idx):
    """The first line of the prototype block directly above the body brace."""
    k = open_idx - 1
    while k > 0:
        s = pre[k - 1].strip()
        if not s or s.startswith("//") or s.startswith("#"):
            break
        k -= 1
    return k


def _emitted_degenerate(helper):
    """True when ``helper`` holds no work of its own.

    A run whose extracted text works out to nothing but the declarations it
    moved and a bare status return gains a function without making the host
    any simpler, so such a helper is not worth emitting.

    A declaration whose name sits inside the declarator (``T *__shifted(T,2)
    name;``, ``int (__stdcall *name)(int);``) counts as a declaration here too,
    so a helper carrying only such lines cannot pass for work merely because
    :data:`_PLAIN_DECL_RE` does not spell that form.
    """
    started = False
    for line in helper:
        code = _code(line)
        if not code:
            continue
        if code == "{":
            started = True
            continue
        if code == "}":
            break
        if not started:
            continue                  # the header and the leading comments
        if (_PLAIN_DECL_RE.match(code) or _TRIVIAL_RET_RE.match(code)
                or _opaque_decl_name(code)):
            continue
        return False
    return True
    return True


def _emitted_calm(helper):
    """True when the emitted helper text is itself calm.

    ``_calm`` judges the candidate run in the caller, where the declarations
    moved into the helper are not counted against it yet and a ``goto`` is not
    yet a status ``return``.  The helper that comes out can therefore hold more
    statements or more exits than the run it was cut from, so the text is
    checked here against the same three limits before it is written.
    """
    started = False
    depth = 0
    inner = []
    for line in helper:
        code = _code(line)
        if not started:
            if code == "{":
                started = True
            continue
        if code == "}" and depth == 0:
            break
        depth += code.count("{") - code.count("}")
        inner.append(line.rstrip())
    if not inner:
        return True
    before, peak = _brace_depths(inner)
    if max(peak) - before[0] >= INDENT_LIMIT:
        return False
    stmts, rets = _stmt_index(inner)
    if stmts[len(inner)] >= HOT_LINES:
        return False
    if rets[len(inner)] >= HOT_RETURNS:
        return False
    return True

# --- the pass ----------------------------------------------------------------

def _split_once(func, out, pre):
    """Extract one region.  Returns a description tuple, or None."""
    open_idx, close_idx = _find_body(pre)
    if open_idx < 0 or close_idx - open_idx < 10:
        return None

    parsed = _parse_header(_header_text(pre, open_idx))
    if parsed is None:
        return None
    fname, func_ret, arg_items, origin = parsed

    decl_idx, decl_items, opaque = _declarations(pre, open_idx, close_idx)
    body_first = (max(decl_idx) + 1) if decl_idx else open_idx + 1
    body_last = close_idx
    if body_last <= body_first:
        return None

    step = _body_indent(pre, body_first, body_last)
    if step <= 0 or step > 8:
        return None

    blocks = []
    _collect_blocks(pre, body_first, body_last, step, blocks)
    if not blocks:
        return None
    top_units = blocks[0][0]

    # A constructor's body is largely straight-line field initialisation, which
    # is exactly the run the pass would otherwise cut out first.  There, only a
    # run holding a conditional or a loop is worth a helper: a constructor with
    # neither judgement nor loop logic is left whole.
    ctor = _is_constructor(origin, func)
    if ctor and not _logic_units(blocks):
        return None

    reasons = _hot_reasons(pre, body_first, body_last - 1, step,
                           len(decl_items))
    if not reasons:
        return None

    unreadable = [name for (_i, name) in opaque]
    all_loops = []
    all_switches = []
    for units, _ind in blocks:
        for u in units:
            if u.is_loop_or_switch():
                all_loops.append((u.head, u.end))
            if u.kind == "switch":
                all_switches.append((u.head, u.end))
    # The ``case`` arms of every switch are taken from the switch text itself
    # rather than from the block walk: an arm body is not aligned with the
    # switch body indent, and a nested switch need not surface as a unit of its
    # own block.  The walk still owns ``all_loops``, which the ``break`` gate
    # reads; the switches found here are unioned in so the ``case`` gate sees
    # the same set of complete switches.
    case_groups = _case_groups(pre)
    for (sw, _li, brace, close, _arms) in case_groups:
        if (sw, close) not in all_switches:
            all_switches.append((sw, close))
    # A scattered ``switch`` leaves no ``case`` label to key on: the compiler
    # emitted one subtraction per case value and tested each difference for
    # zero.  Those arms are grouped by ``_delta_groups`` and offered on the same
    # footing as the printed ones, tagged so ``_arm_candidates`` knows they
    # carry their own indents and that no single brace bounds them.
    delta_groups = _delta_groups(pre)
    ladder_groups = []
    for grp in delta_groups:
        sw, _li, _a, grp_close, _arms = grp
        if (sw, grp_close) not in all_switches:
            all_switches.append((sw, grp_close))
        case_groups = tuple(case_groups) + (grp,)
        ladder_groups.append(sw)
    # A random ``switch`` the compiler did not lay out as a subtraction
    # ladder leaves one equality test per case value on the same expression;
    # ``_lit_groups`` collects those arms.  They are offered on the same
    # footing and tagged the same way: no brace bounds them, each arm sits at
    # the indent of its own body.
    lit_groups = _lit_groups(pre)
    lit_lines = []
    for grp in lit_groups:
        sw, _li, _a, grp_close, _arms = grp
        if (sw, grp_close) not in all_switches:
            all_switches.append((sw, grp_close))
        case_groups = tuple(case_groups) + (grp,)
        lit_lines.append(sw)
    index = _Index(pre, decl_items, arg_items, body_first, body_last,
                   all_loops, all_switches, unreadable, case_groups,
                   ladder_groups, lit_lines)

    cands = _candidates(pre, blocks, top_units, index, decl_items, arg_items,
                        func_ret)
    # A whole-run candidate is preferred, but the search can keep proposing
    # runs that the emitted-text checks then reject, so the ``case`` arms are
    # offered behind them rather than only as a fallback: the pass takes the
    # first candidate that emits, and an arm is considered once no whole run
    # does.  The switch itself stays in the caller.
    if index.case_groups:
        cands = list(cands) + _arm_candidates(pre, index, func_ret)
    if not cands:
        return None

    # A candidate the extraction rules admit can still be one whose emitted
    # text does not stand up: a delimiter the run was cut out of, or a host
    # local the helper would name without being passed it.  The emitted text
    # is therefore checked as a unit before it is written, and a candidate
    # that fails is dropped in favour of the next one rather than emitted.
    # A run that already reaches HOT_LINES statements once the declarations it
    # moves in are counted cannot emit a calm helper: _build_helper prepends
    # those declarations and _rewrite_exits only turns exits into status
    # returns, so the helper body holds at least cand.stmts + len(moved)
    # statements.  Skipping here only saves building the text; the full text
    # check below still decides the rest.
    for cand in cands:
        if cand.stmts + len(cand.moved) >= HOT_LINES:
            continue
        if ctor and not _run_has_logic(pre, cand.first, cand.last):
            continue
        if _HELPER_CALL_RE.search("\n".join(pre[cand.first:cand.last + 1])):
            continue
        built = _build_helper(cand, pre, step, fname, origin, func, decl_items, out)
        if built is None:
            continue
        hname, helper, call = built

        if not _emitted_balanced(helper):
            continue
        if _emitted_degenerate(helper):
            continue

        if not _emitted_calm(helper):
            continue
        if not _emitted_balanced(call):
            continue
        moved_names = set(name for (_a, name, _b) in cand.moved)
        args_seen = set(cand.args)
        leaked = set()
        for (line_idx, atype, name, arr) in decl_items:
            if name not in moved_names and name not in args_seen:
                leaked.add(name)
        if _emitted_leaks(helper, leaked):
            continue

        host = list(out)
        for (line_idx, atype, name, arr) in decl_items:
            if name in moved_names:
                host[line_idx] = None
        host[cand.first:cand.last + 1] = call
        proto = _helper_proto(helper)
        if proto:
            # The helper is appended below the host function, so the host (and
            # any helper written earlier) would call it before its definition.
            # A forward declaration at the very top keeps the call site legal
            # C++ without moving the definition away from the tail.
            at = _header_first_line(pre, open_idx)
            host[at:at] = [proto, ""]
        host.extend(helper)

        # The reverse of the leak check above: a local moved into the helper is
        # blanked out of the host, so the host must not go on naming it.  A use
        # the candidate's own range analysis missed would leave the master with
        # a bare identifier and the whole function uncompilable, so the emitted
        # host text is checked for it before anything is written.
        if _emitted_orphan_uses([x for x in host if x is not None], moved_names):
            continue
        if not _emitted_balanced([x for x in host if x is not None]):
            continue

        # ---- apply ------------------------------------------------------
        out[:] = host
        return (hname, len(cand.args), cand.stmts, cand.status, reasons)
    return None


# --- goto inlining ------------------------------------------------------------

_TAIL_BANNER_RE = re.compile(r"^//\s*(\S+): split out of ")
_TAIL_RETURN_STMT_RE = re.compile(r"^return\b.*;$")
_TAIL_GOTO_REF_RE = re.compile(r"\bgoto\s+([A-Za-z_][A-Za-z0-9_]*)\s*;")
_TAIL_CTRL_HEAD_RE = re.compile(r"^(?:if|while|for|switch)\b.*\)\s*$|^else\b")
# Words that never belong to a copied tail: a ``case``/``default``/``else``
# line is anchored to the construct it was printed in, and ``continue`` binds
# to the loop the jump lands in.  ``break`` is allowed only as the terminator
# and ``goto`` as an ordinary statement, both checked in ``_tail_accepted``.
_TAIL_END_WORD_RE = re.compile(r"\b(case|default|continue)\b")
_TAIL_DECL_RE = re.compile(
    r"^(?:const\s+|static\s+|volatile\s+|unsigned\s+|signed\s+|struct\s+|"
    r"union\s+|enum\s+|class\s+)*[A-Za-z_]\w*\s*\**\s*([A-Za-z_]\w*)"
    r"\s*(?:=|;|\[)")
_TAIL_KEYWORDS = set("return goto if else for while do switch case default break "
                     "continue nullptr true false NULL sizeof".split())
TAIL_MAX = 20


def _tail_strip_literals(s):
    s = re.sub(r'"(?:[^"\\]|\\.)*"', '""', s)
    return re.sub(r"'(?:[^'\\]|\\.)*'", "''", s)


def _tail_net(line):
    s = _tail_strip_literals(_code(line))
    return s.count("{") - s.count("}")


def _tail_regions(lines):
    """Split ``lines`` at every helper banner, a banner opening its region."""
    out = []
    start = 0
    for i, line in enumerate(lines):
        if i and _TAIL_BANNER_RE.match(str(line)):
            out.append((start, i))
            start = i
    out.append((start, len(lines)))
    return out


def _tail_depths(lines):
    dep = []
    d = 0
    for line in lines:
        dep.append(d)
        d += _tail_net(line)
    return dep


def _tail_comment(line):
    """True when ``line`` is a comment-only line (not blank)."""
    s = str(line)
    if "\x01" in s or "\x02" in s:
        s = ida_lines.tag_remove(s)
    return s.strip().startswith("//")


def _tail_accepted(lines, first, last):
    """Labels in ``[first, last)`` whose tail is a straight run to an exit.

    The tail is the run of lines after the label, at the label's own brace
    depth, that stays at the label's indentation and ends with one of the
    statements that leave the construct the label sits in: a ``return``, the
    ``break`` of a switch arm, or a single ``goto`` to a label defined
    elsewhere.  A nested label, a ``case``/``default``/``else`` word or a
    ``continue`` stops the walk: such a line belongs to the construct it was
    printed in, not to the jump site a copy would be pasted at.

    Hex-Rays prints a label that sits inside a statement at column 0, so for
    such a label the first line under it cannot be taken as the run's indent:
    the run is re-baselined as the lines at the label's depth step back, which
    is what lets the ``goto`` at 0x430498 (``case 10``) to ``LABEL_88`` in the
    ``case 9`` arm be folded into a copy of that arm's free-and-return tail.
    """
    dep = _tail_depths(lines[first:last])
    loops = None
    res = []
    for li in range(last - first):
        c = _code(lines[first + li])
        if not _LABEL_RE.match(c):
            continue
        name = c[:-1].strip()
        if name in _TAIL_KEYWORDS:
            continue                   # a switch label, not a jump target
        d0 = dep[li]
        i0 = None
        tail = []
        j = li + 1
        kind = None
        while j < last - first:
            if len(tail) >= TAIL_MAX:
                break
            cj = _code(lines[first + j])
            if not cj:
                if _tail_comment(lines[first + j]):
                    tail.append(first + j)   # copied with the tail
                j += 1
                continue
            if _LABEL_RE.match(cj) or _TAIL_END_WORD_RE.search(cj) \
                    or dep[j] < d0:
                break
            if re.match(r"^else\b", cj) and not any(
                    _code(lines[k]).startswith("if") for k in tail):
                break                  # an ``else`` with no ``if`` in the tail
            if cj.startswith("}") and dep[j] == d0:
                break
            ij = _indent(str(lines[first + j]))
            if i0 is None:
                i0 = ij
            elif dep[j] == d0 and ij < i0:
                # Hex-Rays prints a label that sits inside a statement at
                # column 0, so that label's own indent says nothing about the
                # run under it: re-baseline on the first deeper statement and
                # keep re-baselining while the run at the label's depth keeps
                # stepping back, as ``SysFreeString(v75);`` followed by the
                # ``return ret;`` the goto was aiming at both do.
                if _indent(str(lines[first + li])) == 0:
                    i0 = ij
                else:
                    break
            if dep[j] == d0 and ij == i0:
                # The terminator is the last statement of the tail and it
                # leaves the label's construct, so the copy ends the same way.
                if _TAIL_RETURN_STMT_RE.match(cj):
                    tail.append(first + j)
                    kind = "return"
                    break
                if _BREAK_STMT_RE.match(cj):
                    tail.append(first + j)
                    kind = "break"
                    break
                mg = _GOTO_STMT_RE.match(cj)
                if mg and mg.group(1) != name:
                    tail.append(first + j)
                    kind = "goto"
                    break
            elif re.search(r"\bbreak\b", cj):
                # A ``break`` nested in a block belongs to the loop or switch
                # around that block; pasting the tail elsewhere would rebind
                # it, so such a run is not straight.
                break
            tail.append(first + j)
            j += 1
        if kind is None or not tail:
            continue
        if kind == "break":
            # A ``break`` at the label's own depth belongs to the switch arm
            # only when no loop body of that depth encloses it: a loop header
            # one level up means the break leaves the loop, and pasting it at
            # another jump site would rebind it to whatever loop is there.
            if loops is None:
                loops = _loop_spans(lines[first:last])
            kk = tail[-1] - first
            if any(a <= kk <= b and dep[a] == d0 - 1 for (a, b) in loops):
                continue
        if name in _tail_goto_targets(lines, tail):
            continue                   # jumps back into its own copy
        res.append(dict(name=name, li=first + li, tail=tail, d0=d0, i0=i0,
                        kind=kind, first=first, last=last))
    return res


def _tail_goto_targets(lines, tail):
    """Names of the labels the ``goto``s of ``tail`` jump to."""
    out = set()
    for k in tail:
        for m in _TAIL_GOTO_REF_RE.finditer(_code(lines[k])):
            out.add(m.group(1))
    return out


def _loop_spans(lines):
    """``(header, last)`` of every loop of ``lines``.

    A braced body ends at its closing brace, an unbraced one at the end of
    its single statement.  Used to tell a switch arm's ``break`` from one
    that belongs to a loop: pasting the latter at another site would rebind
    it to that site's loop.
    """
    pre = [str(l) for l in lines]
    n = len(pre)
    out = []
    for k in range(n):
        c = _code(lines[k])
        if not re.match(r"^(for|while|do)\b", c) or c.endswith(";"):
            continue
        si = _indent(pre[k])
        head_end = _stmt_end(pre, k, n)
        op = _next_ne(pre, head_end + 1, n)
        if op is None:
            continue
        if _indent(pre[op]) == si and pre[op].strip().startswith("{"):
            cl = _find_close(pre, op, n, si)
            if cl is not None:
                out.append((k, cl))
        else:
            out.append((k, _stmt_end(pre, op, n)))
    return out


def _tail_block_span(lines, li, d0, a, b):
    """``(open_index, close_index)`` of the block holding a label at depth d0."""
    dep = _tail_depths(lines[a:b])
    i = 0
    for i in range(b - a):
        if a + i == li:
            break
    h = None
    for k in range(i, -1, -1):
        if dep[k] == d0 - 1:
            h = a + k
            break
    end = None
    for k in range(i, b - a):
        if dep[k] < d0:
            end = a + k
            break
    if end is None:
        end = b
    return h, end


def _tail_names(lines, idxs):
    words = set()
    for k in idxs:
        words |= set(_IDENT_RE.findall(_tail_strip_literals(_code(lines[k]))))
    return words - _TAIL_KEYWORDS


def _tail_decl_index(lines, h, end, i0):
    """name -> index of the first declaration of that name at the block's level."""
    out = {}
    if h is None:
        return out
    for i in range(h + 1, end):
        c = _code(lines[i])
        if not c or _indent(str(lines[i])) != i0:
            continue
        if re.match(r"^(return|goto|if|else|for|while|do|switch|case|default|"
                    r"break|continue)\b", c):
            continue
        m = _TAIL_DECL_RE.match(c)
        if m and m.group(1) not in _TAIL_KEYWORDS:
            out.setdefault(m.group(1), i)
    return out


def _tail_top_statements(lines, idxs):
    n = 0
    d = 0
    for j in idxs:
        c = _code(lines[j])
        d += _tail_net(lines[j])
        if d == 0 and c.endswith((";", "}")):
            n += 1
    return n


def _tail_rel_indents(codes, obs):
    """Relative indent of each copied tail line, from the openers in the copy.

    Hex-Rays prints a label that sits inside a statement at column 0, so the
    lines copied by ``_inline_gotos`` are re-based through ``x["i0"]``, the
    smallest indent in the run.  A line one step deeper than the tail's head
    (``SysFreeString`` under ``LABEL_88``) then keeps a step no opener of the
    copy accounts for.  Walk the copy with a frame stack instead: a ``{`` opens
    a block at its own emitted column, a control head that is not followed by
    ``{`` opens a single-statement frame, ``else`` closes that frame, ``}``
    returns to its frame's column, and lines inside unbalanced parentheses keep
    their observed offset.  ``obs`` is each line's observed indent relative to
    the tail's head.
    """
    n = len(codes)
    out = [0] * n
    cur = 0
    frames = []
    i = 0
    while i < n:
        c = codes[i]
        if c.startswith("}"):
            if frames:
                cur = frames.pop()[1]
            out[i] = cur
            cur = (frames[-1][1] + 2) if frames else 0
            i += 1
            continue
        if c.startswith("else") and frames and frames[-1][0] == "single":
            cur = frames.pop()[1]
        out[i] = cur
        bal = _balance_delta(c)
        j = i
        while bal > 0 and j + 1 < n:
            j += 1
            out[j] = out[i] + max(obs[j] - obs[i], 0)
            bal += _balance_delta(codes[j])
        last = codes[j]
        if last.endswith("{"):
            frames.append(("block", out[j]))
            cur = out[j] + 2
        elif _TAIL_CTRL_HEAD_RE.match(last) and not last.endswith(";"):
            if (codes[j + 1] if j + 1 < n else "") != "{":
                frames.append(("single", out[j]))
                cur = out[j] + 2
        elif frames and frames[-1][0] == "single":
            cur = frames.pop()[1]
        i = j + 1
    return out


def _inline_gotos(lines):
    """Replace ``goto L;`` by the tail it skips to, where that tail can be copied.

    A label is inlined only when its tail is a straight run to a return, every
    ``goto L;`` sits in the same region as the label, and the tail names no
    local the destination block declares only after a jump could reach it.
    Each inlined label is then dropped.  Anything the checks do not admit is
    left with its ``goto`` untouched, so the function still reads correctly.
    """
    rg = _tail_regions(lines)
    codes = [_code(l) for l in lines]

    chosen = {}
    for (a, b) in rg:
        for x in _tail_accepted(lines, a, b):
            name = x["name"]
            pat = re.compile(r"\bgoto\s+%s\s*;" % re.escape(name))
            refs = [i for i in range(a, b) if pat.search(codes[i])]
            if not refs:
                continue
            if any(pat.search(codes[i]) for i in range(len(lines))
                   if not (a <= i < b)):
                continue               # a jump from another region
            h, end = _tail_block_span(lines, x["li"], x["d0"], a, b)
            decls = _tail_decl_index(lines, h, end, x["i0"])
            # A name the tail itself declares at its own level is declared
            # again by every copy of the tail, so a jump to the label
            # cannot skip it: the copy brings its own declaration along.
            tdecls = _tail_decl_index(lines, x["li"], x["tail"][-1] + 1,
                                      x["i0"])
            need = ((_tail_names(lines, x["tail"]) & set(decls))
                    - set(tdecls))
            if any(i <= decls[n] for n in need for i in refs):
                continue               # a jump past the declaration it needs
            if any(not (h < i < end) for n in need for i in refs):
                continue               # a jump from outside that block
            # A label reached by many jumps (an error epilogue such as
            # ``done:``, which every failing arm jumps to) is left alone:
            # copying its tail at every jump would multiply the same code
            # as many times as the label has references.  The label and its
            # ``goto``s stay, which is still correct C++.
            if len(refs) > _INLINE_MAX_REFS:
                continue
            chosen[name] = (a, b, x)
    if not chosen:
        return lines

    repl = {}
    for i, l in enumerate(lines):
        c = codes[i]
        m = _GOTO_STMT_RE.match(c)
        m2 = _COND_GOTO_RE.match(c)
        if not (m or m2):
            continue
        name = m.group(1) if m else m2.group(2)
        if name not in chosen:
            continue
        _a, _b, x = chosen[name]
        tl = [lines[j] for j in x["tail"]]
        pad = " " * _indent(str(l))
        rel = _tail_rel_indents([codes[j] for j in x["tail"]],
                                [_indent(str(lines[j])) - x["i0"]
                                 for j in x["tail"]])
        if m:
            p = i - 1
            while p >= 0 and not codes[p]:
                p -= 1
            ctrl = (p >= 0 and _indent(str(lines[p])) < _indent(str(l))
                    and _TAIL_CTRL_HEAD_RE.match(codes[p]) is not None)
            new = []
            if ctrl and _tail_top_statements(lines, x["tail"]) > 1:
                hp = " " * _indent(str(lines[p]))
                new.append(hp + "{")
                for s, r in zip(tl, rel):
                    new.append(pad + " " * max(r, 0) + str(s).strip())
                new.append(hp + "}")
            else:
                for s, r in zip(tl, rel):
                    new.append(pad + " " * max(r, 0) + str(s).strip())
            repl[i] = new
        else:
            cond = m2.group(1).strip()
            new = [pad + "if ( %s )" % cond, pad + "{"]
            for s, r in zip(tl, rel):
                new.append(pad + "  " + " " * max(r, 0) + str(s).strip())
            new.append(pad + "}")
            repl[i] = new

    drop = {x["li"]: x["name"] for (_a, _b, x) in chosen.values()}
    out = []
    for i, l in enumerate(lines):
        if i in repl:
            for s in repl[i]:
                out.append((None, _Line(s, None)))
        else:
            out.append((i, l))
    # A copied tail may itself end in ``goto M;``.  When ``M``'s tail was
    # inlined in the same pass, ``M``'s label would be dropped while that
    # fresh copy now names it -- the copy was not in the text when the
    # references were counted.  So a label is only dropped when nothing
    # jumps to it any more; one that a copy still names stays, and its own
    # copies are inlined on the next pass, which is how a jump chain folds.
    used = set()
    for (_i, l) in out:
        for mm in _TAIL_GOTO_REF_RE.finditer(_code(l)):
            used.add(mm.group(1))
    res = []
    for (i, l) in out:
        if i is not None and i in drop and drop[i] not in used:
            continue
        res.append(l)
    return res


INLINE_PASSES = 6
INLINE_GROWTH = 4
# A label with more inbound jumps than this is not inlined: the copy is
# emitted once per jump, so a label reached from every failing arm (the
# ``done:`` error epilogue) would repeat its tail a hundred times.
_INLINE_MAX_REFS = 8


def _fold_gotos(lines):
    """Run the goto inliner until a pass finds nothing more to copy.

    One pass only reaches the labels whose tail already ends in a
    ``return``.  A label whose tail ends in ``goto M;`` becomes copyable
    in the next pass, once ``M``'s tail has been pasted after it, so the
    passes are repeated: that chains the copies and removes the long jump
    chains.  The loop stops when a pass changes nothing, or when the body
    has grown past ``INLINE_GROWTH`` times its pre-inline size, which
    keeps a pathological chain from expanding without bound.
    """
    base = max(len(lines), 1)
    cur = lines
    for _ in range(INLINE_PASSES):
        out = _drop_fallthrough_gotos(_inline_gotos(cur))
        if [str(x) for x in out] == [str(x) for x in cur]:
            return out
        if len(out) > INLINE_GROWTH * base:
            return cur               # would expand too far: keep the last
        cur = out
    return cur


_FALLTHROUGH_GOTO_RE = re.compile(
    r"^if\s*\(\s*\w+\s*==\s*\d+\s*\)\s*goto\s+([A-Za-z_]\w*);\s*$")


def _drop_fallthrough_gotos(lines):
    """Drop a dispatch ``goto L;`` when ``L:`` is the very next line.

    The status code then falls straight into the label, so the test only adds
    noise to the caller (it was produced because the moved region really did
    jump to that label, before the label followed the call).
    """
    pre = [ida_lines.tag_remove(x).strip() for x in lines]
    out = []
    for i, line in enumerate(lines):
        m = _FALLTHROUGH_GOTO_RE.match(pre[i])
        if m:
            j = i + 1
            while j < len(pre) and not pre[j]:
                j += 1
            if j < len(pre) and pre[j] == m.group(1) + ":":
                continue
        out.append(line)
    return out


# --- status comment refresh ---------------------------------------------------

_STATUS_LINE_RE = re.compile(r"^(\s*//\s*status:\s*)(.*)$")
_STATUS_GOTO_RE = re.compile(
    r"^if\s*\(\s*(st_\w+)\s*==\s*(\d+)\s*\)\s*goto\s+([A-Za-z_]\w*)\s*;\s*$")
_STATUS_BREAK_RE = re.compile(
    r"^if\s*\(\s*(st_\w+)\s*==\s*(\d+)\s*\)\s*break\s*;\s*$")
_STATUS_RETURN_RE = re.compile(
    r"^if\s*\(\s*(st_\w+)\s*==\s*(\d+)\s*\)\s*return(?:\s+(.*?))?;\s*$")
_STATUS_BLOCK_RE = re.compile(r"^if\s*\(\s*(st_\w+)\s*==\s*(\d+)\s*\)\s*$")
_STATUS_HELPER_RE = re.compile(r"\b([A-Za-z_]\w*_part\d+)\s*\(")


def _status_dispatch(plain):
    """Collect what the caller's text does for each helper status code.

    ``plain`` is the stripped final text.  A status test appears either as a
    one-line dispatch (``return``, ``goto``, ``break``) or as an ``if ( s == n )``
    header whose tail the goto inliner copied into a block beneath it.  The
    value returned per status is the action text as the caller now spells it.
    """
    tests = {}
    total = len(plain)
    i = 0
    while i < total:
        s = plain[i]
        m = _STATUS_GOTO_RE.match(s)
        if m:
            tests.setdefault(m.group(1), {})[int(m.group(2))] = \
                "goto " + m.group(3)
            i += 1
            continue
        m = _STATUS_BREAK_RE.match(s)
        if m:
            tests.setdefault(m.group(1), {})[int(m.group(2))] = "break"
            i += 1
            continue
        m = _STATUS_RETURN_RE.match(s)
        if m:
            what = (m.group(3) or "").strip()
            tests.setdefault(m.group(1), {})[int(m.group(2))] = \
                ("return " + what) if what else "return"
            i += 1
            continue
        m = _STATUS_BLOCK_RE.match(s)
        if m and i + 1 < total and plain[i + 1] == "{":
            j = i + 2
            depth = 1
            body = []
            while j < total:
                t = plain[j]
                d = t.count("{") - t.count("}")
                if not t and not d:
                    j += 1
                    continue
                depth += d
                if depth <= 0:
                    break
                if t:
                    body.append(t)
                j += 1
            if body:
                tests.setdefault(m.group(1), {})[int(m.group(2))] = \
                    "{ " + " ".join(body) + " }"
            i = j + 1
            continue
        i += 1
    return tests


def _refresh_status_comments(lines):
    """Re-derive each helper's ``status:`` comment from the caller's text.

    The summary is written when the candidate is emitted, before the goto
    inliner and the fall-through pass run, so a ``goto LABEL_n`` clause can
    outlive the label whose tail was copied to the call site.  Every clause is
    therefore rebuilt from the dispatch lines the caller keeps, so it can only
    name an action the text performs.  A clause whose own test was dropped as
    a fall-through keeps its wording with a note, because the label it jumps
    to still follows the call.
    """
    plain = [str(x).strip() for x in lines]
    tests = _status_dispatch(plain)
    defined = set()
    for s in plain:
        if _LABEL_RE.match(s):
            defined.add(s[:-1].strip())
    out = list(lines)
    for i, s in enumerate(plain):
        m = _STATUS_LINE_RE.match(s)
        if not m:
            continue
        name = None
        for j in range(i + 1, min(i + 8, len(plain))):
            hm = _STATUS_HELPER_RE.search(plain[j])
            if hm:
                name = hm.group(1)
                break
        if name is None:
            continue
        actions = tests.get("st_" + name.rsplit("_", 1)[-1], {})
        clauses = re.split(r",\s*(?=\d+\s*=\s*)", m.group(2))
        parts = [clauses[0].strip()]
        for clause in clauses[1:]:
            cm = re.match(r"(\d+)\s*=\s*(.*)$", clause.strip())
            if not cm:
                parts.append(clause.strip())
                continue
            code, old = int(cm.group(1)), cm.group(2).strip()
            if code in actions:
                parts.append("%d = %s" % (code, actions[code]))
                continue
            gm = re.match(r"goto\s+([A-Za-z_]\w*)$", old)
            if gm and gm.group(1) in defined:
                parts.append("%d = %s (falls through)" % (code, old))
        raw = str(lines[i])
        lead = raw[:len(raw) - len(raw.lstrip(" "))]
        rebuilt = lead + m.group(1) + ", ".join(parts)
        if rebuilt != raw:
            out[i] = _Line(rebuilt, None)
    return out


# --- colour tags for synthesised lines ---------------------------------------

_T_ON = "\x01"
_T_OFF = "\x02"
_T_KW = " "           # SCOLOR_KEYWORD
_T_SYM = "\t"         # SCOLOR_SYMBOL
_T_NUM = "\x0c"       # SCOLOR_NUMBER
_T_CMT = "\x0c"       # SCOLOR_CMT
_T_TYPE = "\x17"      # SCOLOR_TYPE
_T_LOC = "\x18"       # SCOLOR_TNUM: a local variable name
_T_ARG = "!"          # SCOLOR_ARGNAME
_T_DEM = "\x08"       # SCOLOR_DEMNAME
_T_IMP = '"'          # SCOLOR_IMPNAME
_T_STR = "\x19"       # string literal
_T_GRP = "6"          # SCOLOR_SEMSPAN

_T_KEYWORDS = set("""
return goto if else for while do switch case default break continue
nullptr true false NULL sizeof __cdecl __stdcall __thiscall __fastcall
auto register volatile extern typedef struct union enum class public private
protected new delete throw try catch const static signed unsigned
""".split())

_T_LIBC = set("""
memset memcpy memmove memcmp strlen strcpy strncpy strcmp strncmp sprintf
malloc calloc realloc free abs
""".split())

_T_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
_T_GLOBAL_HINT_RE = re.compile(r"_(?:dword|byte|word|qword|str|ptr)_\d|[A-Z]{2,}\d+")
_T_GLOBAL_PREFIX = ("g_", "Mso", "CMso", "IMso", "Shr", "Cursor_", "IDC_")

_T_TOKEN_RE = re.compile(
    r'"(?:[^"\\]|\\.)*"'                        # string literal
    r"|'(?:[^'\\]|\\.)*'"                       # character literal
    r"|0[xX][0-9A-Fa-f]+[uUlL]*|\d+[uUlL]*"     # number
    r"|[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*"
    r"|->|\+\+|--|<<=|>>=|==|!=|<=|>=|&&|\|\||<<|>>"
    r"|[-+*/%&|^~!=<>?:;,.()\[\]{}]")

_T_PROTO_RE = re.compile(
    r"^(static\s+)?(.+?)\s+(__[a-z]+)\s+([A-Za-z_][A-Za-z0-9_:]*)\((.*)\)\s*$")

_T_DECL_LINE_RE = re.compile(
    r"^((?:const\s+|static\s+|volatile\s+|unsigned\s+|signed\s+|struct\s+|"
    r"union\s+|enum\s+|class\s+)*[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(\*+)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*((?:\[[^\]]*\])*)\s*;\s*$")


def _t_span(colour, text):
    return _T_ON + colour + text + _T_OFF + colour


def _t_kw(word):
    return _t_span(_T_KW, word)


def _t_sym(text):
    return _t_span(_T_SYM, text)


def _t_name(name):
    return _T_ON + _T_GRP + _T_ON + name + _T_OFF + _T_GRP


def _t_word(name):
    return _T_ON + _T_GRP + _T_OFF + name + _T_OFF + _T_GRP


def _t_global(name):
    return (_T_ON + _T_GRP + _T_ON + _T_ON + _T_DEM + name
            + _T_OFF + _T_DEM + _T_OFF + _T_GRP)


def _t_import(name):
    return (_T_ON + _T_GRP + _T_ON + _T_ON + _T_IMP + name
            + _T_OFF + _T_IMP + _T_OFF + _T_GRP)


def _t_libc(name):
    return _t_span(_T_DEM, name)


def _t_split_comment(text):
    """``(code, comment)``, the comment starting at a ``//`` outside quotes."""
    q = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if q is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            return text[:i], text[i:]
        i += 1
    return text, ""


def _t_next_char(text, at):
    for ch in text[at:]:
        if not ch.isspace():
            return ch
    return ""


def _t_type_parts(type_text):
    out = []
    for word in type_text.split():
        if word in _SCALARS or word in _T_KEYWORDS:
            out.append(word)
        else:
            out.append(_t_word(word))
    return " ".join(out)


def _t_is_global(name):
    if name in _T_LIBC:
        return False
    if _T_GLOBAL_HINT_RE.search(name):
        return True
    return name.startswith(_T_GLOBAL_PREFIX)


def _tag_statement(text):
    """Colour a synthesised statement line token by token."""
    out = []
    i = 0
    n = len(text)
    prev = ""
    while i < n:
        m = _T_TOKEN_RE.match(text, i)
        if not m:
            out.append(text[i])
            i += 1
            continue
        tok = m.group(0)
        i = m.end()
        first = tok[0]
        if first == '"' or first == "'":
            out.append(_t_span(_T_STR, tok))
        elif first.isdigit():
            out.append(_t_span(_T_NUM, tok))
        elif first.isalpha() or first == "_":
            if tok in _T_KEYWORDS and tok != "sizeof":
                out.append(_t_kw(tok))
            elif tok == "sizeof":
                out.append(_t_sym(tok))
            elif tok in _SCALARS:
                out.append(_t_span(_T_TYPE, tok))
            elif prev in ("->", "."):
                out.append(_t_sym(tok))
            elif tok.startswith("LABEL_"):
                out.append(_t_kw(tok))
            elif (tok.isupper() and len(tok) > 2) or tok[:1].isdigit():
                out.append(_t_kw(tok))         # a macro such as IDC_ARROW
            elif tok.startswith("tag") and len(tok) > 3 and tok[3].isupper():
                out.append(_t_span(_T_TYPE, tok))
            elif tok in _T_LIBC:
                out.append(_t_libc(tok))
            elif _t_next_char(text, i) == "(":
                out.append(_t_import(tok) if tok[:1].isupper()
                           and not _t_is_global(tok) else _t_global(tok))
            elif _t_is_global(tok):
                out.append(_t_global(tok))
            else:
                out.append(_t_span(_T_LOC, tok))
        else:
            out.append(_t_sym(tok))
        prev = tok
    return "".join(out)


def _tag_declaration(text, m):
    pad = text[:len(text) - len(text.lstrip(" "))]
    type_text = m.group(1).strip()
    stars = m.group(2) or ""
    name = m.group(3)
    arr = m.group(4) or ""
    first = type_text.split()[0]
    outer = _T_TYPE if first.startswith("_") else _T_ARG
    body = [_t_type_parts(type_text)]
    if stars:
        body.append(" " + stars + _t_name(name))
    else:
        body.append(" " + _t_name(name))
    body.append(arr)
    return (pad + _T_ON + outer + "".join(body) + _T_OFF + outer
            + _t_sym(";"))


def _tag_prototype(text, m):
    pad = text[:len(text) - len(text.lstrip(" "))]
    static, ret, cc, name, params = m.groups()
    first = ret.split()[0]
    outer = _T_TYPE if first.startswith("_") else _T_ARG
    body = []
    if static:
        body.append(_t_kw("static") + " ")
    body.append(_t_type_parts(ret) + " ")
    body.append(_t_kw(cc) + " ")
    body.append(_t_name(name))
    body.append(_t_sym("("))
    body.append(params)
    body.append(_t_sym(")"))
    return pad + _T_ON + outer + "".join(body) + _T_OFF + outer


def _tag_line(text):
    """``text`` with the colour tags Hex-Rays would have given it.

    Only lines the split builds itself reach here: a line that carries an
    original index is restored from the printed line instead.  Every form is
    checked against ``tag_remove`` and falls back to plain text if it does not
    hold, so a tag can never change what the line reads.
    """
    if not text or not text.strip():
        return text
    try:
        tagged = _tag_line_inner(text)
    except Exception:
        return text
    if tagged == text:
        return text
    try:
        if ida_lines.tag_remove(tagged) != text:
            return text
    except Exception:
        return text
    return tagged


def _tag_line_inner(text):
    plain = ida_lines.tag_remove(text) if ("\x01" in text or "\x02" in text) \
        else text
    pad = plain[:len(plain) - len(plain.lstrip(" "))]
    body = plain[len(pad):]
    code, comment = _t_split_comment(body)
    if not code.strip():
        return pad + _t_span(_T_CMT, comment)
    trail = ""
    if comment:
        trail = " " + _t_span(_T_LOC, comment)
    stripped = code.strip()
    if stripped in ("{", "}"):
        return pad + _t_sym(stripped) + trail
    m = _T_PROTO_RE.match(code.rstrip())
    if m and not code.strip().endswith(";"):
        return pad + _tag_prototype(code.rstrip(), m) + trail
    m = _T_DECL_LINE_RE.match(code.rstrip())
    if m:
        return pad + _tag_declaration(code.rstrip(), m) + trail
    lead = code[:len(code) - len(code.lstrip(" "))]
    return pad + lead + _tag_statement(code.strip()) + trail


def split_large_function(func, sv):
    """Split ``func``'s printed pseudocode into helper functions.

    ``func`` is a ``cfunc_t`` and ``sv`` its pseudocode vector; the edits are
    made in place.  Returns the number of helpers created.
    """
    if func is None or sv is None:
        return 0
    try:
        n = sv.size()
    except Exception:
        return 0
    if n < 16:
        return 0

    # The printed lines carry colour tags (the \x01..\x02 pairs Hex-Rays keeps
    # for its syntax colours and address overlays).  Their payload digits and
    # brackets are not pseudocode: they corrupt every delimiter count the pass
    # makes, so the whole analysis runs on the plain text.  Each working line
    # still remembers the index of the printed line it was printed from, and
    # the write-back below splices that original line's tags around whatever
    # indentation the pass gave it.  Only text the pass builds itself (a call,
    # a helper header, a rewritten exit) has no original and is written plain.
    raw = [sv[i].line for i in range(n)]
    out = [_Line(ida_lines.tag_remove(r), i) for i, r in enumerate(raw)]
    plain = "\n".join(out)
    if "by HexRays-CppFormatter." in plain and "_part" in plain:
        return 0                              # already split once

    created = 0
    for _ in range(MAX_SPLITS):
        live = [x for x in out if x is not None]
        pre = [x.rstrip() for x in live]
        res = _split_once(func, live, pre)
        if res is None:
            # A pass that finds no helper may still have left text the arm
            # gate cannot see: a ``case`` arm holding a ``goto`` to a label
            # outside the switch is only extractable once the jump has been
            # folded away.  Folding and retrying turns the loop into a
            # split/fold fixed point, so the arms that folding exposes are
            # extracted too rather than left behind by the one ordering.
            folded = _fold_gotos(live)
            if [str(x) for x in folded] == [str(x) for x in live]:
                break
            out = folded
            continue
        out = live
        created += 1
    if created:
        final = _refresh_status_comments(
            _fold_gotos([x for x in out if x is not None]))
        sv.resize(len(final))
        for i, line in enumerate(final):
            src = getattr(line, "src", None)
            if src is None:
                sv[i].line = _tag_line(str(line))
            else:
                sv[i].line = _restore_line(raw[src], _indent(line))
    return created
