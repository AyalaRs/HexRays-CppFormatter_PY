修改来自 https://github.com/ZeroSkill1/HexRays-CppFormatter

# HexRays-CppFormatter (Python port)

Entry point: `hexrays_cpp_reformatter.py` (IDA 9.5+ plugin).
`hexrays_cpp_reformatter.cpp` is the upstream C++ original, kept for reference;
IDA does not load it.  Three helper modules of the Python port sit beside it,
none holding an entry point of its own: `cppfmt_calls.py` (method-call
spelling and named casts), `cppfmt_split.py` (function splitting) and
`cppfmt_clang.py` (libclang-backed syntax check and stub generation).

## Dependencies

Standard library modules only (`re`, `os`, `collections`, `bisect`), plus the
modules bundled with IDA Pro (IDA's embedded Python 3.11):

    ida_name, ida_hexrays, ida_idaapi, ida_kernwin,
    ida_lines, ida_nalt, ida_typeinf, idc

One third-party dependency, used by `cppfmt_clang.py` to syntax-check the
emitted C++ and to build the stub preamble.  It is installed in the conda `ida`
environment:

    clang    21.1.7    the Python bindings (`clang.cindex`)
    libclang 18.1.1    the native `libclang.dll`, under
                       `site-packages/clang/native/`

`libclang` is loaded once, on first use; the version-compatibility check is
disabled because the DLL ships with the wheel and need not match the version
string the bindings ask for.  When the bindings are missing, `cppfmt_clang`
still imports, its `_cindex()` returns `None` and the syntax check is skipped;
every other pass works without it.

`ida-plugin.json` keeps `"pythonDependencies": []` empty; the wheels are
installed into the conda `ida` environment by hand (see the versions above).

Requirements: IDA Pro 9.5 or newer, with the Hex-Rays decompiler (x64/x86)
available.

## Usage

Edit -> Plugins -> `Hex-Rays CppFormatter` toggles the rewriter. Once enabled,
Hex-Rays pseudocode of a decompiled function is rewritten into C++ style
(pseudocode view: F5, or jump into the function again).

Restored so far:

* constructor initializer lists - `CMsoControl::CMsoControl(this, a2)` printed as
the first statement of a constructor becomes `: CMsoControl(a2)`;
* constructor / destructor calls rewritten to standard C++ (`this->CMsoControl(a2)`);
* constructor / destructor *headers* normalised - a constructor printed as
  `CMsoToolbarSet *__thiscall CMsoToolbarSet::CMsoToolbarSet(CMsoToolbarSet *this, ...)`
  becomes `__thiscall CMsoToolbarSet::CMsoToolbarSet(...)`: the return type and
  the implicit `this` parameter are dropped, and a `return this;` tail becomes
  `return;`.  A destructor printed as `void __thiscall CMsoToolbar::~CMsoToolbar(CMsoToolbar *this)`
  becomes `__thiscall CMsoToolbar::~CMsoToolbar()`.  A constructor is recognised
  from the qualified name (its last two `::` components are equal) or from the
  MSVC mangling `??0<Class>@@...` when the printed header carries no
  qualification; a destructor from `??1...` or from a `~`-prefixed name.
expansion is collapsed to `v = new T(args);`, and the dead label plus the
temporary's declaration are removed;
* factory-function call arguments (per-call argument rewriting);
* class-method call spelling - a call printed through the vtable pointer
(`v4->lpVtbl->FEnabled(v4, ...)`) becomes `v4->FEnabled(...)`, with the
implicit `this` moved into the receiver position instead of repeated;
* named casts - a pointer conversion between classes in one inheritance
relation becomes `static_cast<>`, any other pointer conversion (and a pointer
made from an integer) becomes `reinterpret_cast<>`; a cast to a non-pointer
type such as `(char)v9` is left alone; and a cast of the receiver that the
method-call pass just made redundant is dropped;
* argument name annotations - Hex-Rays prefixes an argument it cannot print as a
plain value with the parameter name and a colon (`this: `, `rgcmd: `), carried by
pseudo address tags rather than by the text.  The pass removes the name and the
colon so the argument prints as a plain value; the pseudo tags that carried the
annotation are dropped with it, so the tag-based colouring of the rest of the
line is untouched;
* function splitting - a function whose body has heavy nested `if` structure,
several `return` exits and/or a long block of local declarations is cut into
several functions, with *logically simple* results as the primary criterion.
Each extracted region becomes a `static int <name>_partN(...)`-style helper
(`int __cdecl`), placed after the caller, that returns a status code:
`0` to continue, and one action code per distinct exit of the moved region.
The caller then dispatches on that code with a flat run of one-line tests
(`if ( st_partN == 1 ) return 0;`, `if ( st_partN == 2 ) goto L;`,
`if ( st_partN == 3 ) break;`).  A helper reports status `0` for "continue
after the run".  When the extracted run is the last unit of the caller's body
there is nothing left to continue into, so that outcome would leave the caller
straight through its closing brace; for a non-`void` caller the dispatch
therefore ends with the caller's own fall-through `return 0;`.  Locals used only inside the region move
into the helper; locals shared with the rest of the function are passed by
value (scalars read-only) or by reference
(`T &x`, `T (&x)[N]`, pointers as `T *&x`).  A `goto` that only falls through
to the label printed on the very next line is dropped, and the dropped test is
noted as `(falls through)` in the helper's `status:` comment.  That comment is
written before the goto inliner and the fall-through pass run, so it is rebuilt
from the dispatch lines the caller finally keeps: a clause whose label was
inlined at the call site reads as that tail (for example
`1 = { tbct = 0; return 1; }`) instead of a `goto` to a label that no longer
exists.  A region is only
extracted when it is *calm on its own*: fewer than `HOT_LINES` statements,
brace nesting under `INDENT_LIMIT` and fewer than `HOT_RETURNS` exits, so the
helper that appears is simple regardless of how hot the caller still is.  When
no calm region is left the pass stops instead of moving the complexity into a
helper.  The same three limits are then re-applied to the emitted helper text,
which is longer than the run it was cut from (the declarations that move in and
the status `return`s that replace the `goto`s are not in the run), and a
candidate whose helper would exceed any of them is dropped like any other.
`switch` is never split across: a `case` arm is cut out only as a whole unit,
with its `case` label and the `switch` header left in the caller.  An arm is
offered as a candidate in addition to the ordinary runs, and only when its body
parses as one block, its size lies between `MIN_EXTRACT_STMTS` and
`MAX_EXTRACT_STMTS`, and it is calm.  An arm whose `goto` targets a label
defined in a *sibling* arm is refused, because the jump would cross a `case`
boundary once the arm moved; an arm's own trailing `break` is the one `break`
allowed to leave a region -- the helper returns it as an action code and the
caller re-emits `break;` at the call site, so the arm still leaves the switch
instead of returning from the function.

A `switch` is recognised from the shape the compiler emitted, never from
printed `switch`/`case` text alone.  Three shapes are handled, and each yields
its arms as a label run or a guard expression:

* contiguous values compile to a jump table, which Hex-Rays prints back as a
  `switch` with `case` labels at one indent column -- `_case_groups`, and each
  arm's body sits two columns under its label;
* scattered values compile to a subtraction ladder -- one `v = base - N;` per
  case, each followed by a same-level `v == 0` / `v != 0` test, the case value
  being the running sum of the deltas subtracted so far plus the tested
  constant -- `_delta_steps`, `_delta_chains` and `_delta_groups`.  Such a
  group has no label column at all; each arm sits at the indent of its own
  branch;
* values the compiler tested one by one are printed as repeated
  `if ( expr == K )` / `else if ( expr != K )` guards on one identical
  non-compound expression -- `_lit_groups`, on the same footing as a ladder.
  `_LIT_KEY_TOKENS` rejects a left operand that is a compound expression
  (`x == 1 && y`), which is a boolean test and not a dispatch.

On the targets, `CmdFDispatchCommand` (0x510273) yields 3 `_case_groups` (102
arms over 189 printed `case`/`default` labels, because a run of consecutive
labels shares one arm) plus 1 `_lit_groups` group of 10 arms, and 0 delta
ladder -- its only three `- N` assignments feed a callee argument rather than a
same-level guard.  `FCreateControl` (0x41c907) yields none of the three.  All
three detectors were confirmed live on synthetic ladders and scattered guards,
so none of them is dead code.

The `case` boundary rule is what forces one duplication in the dispatch path.
Raw `case 118:` through `case 125:` of `CmdFDispatchCommand` each run
`g_tempHwnd = (HWND)dword_5A1820[rgcmd_i]; goto LABEL_149;`, and `LABEL_149:` is
defined inside the `default:` branch.  Since a `goto` may never cross a `case`
boundary, that tail is folded over each of its two referrers before the arms
are split, which is why the same two lines appear in `part10` and `part11` and
neither arm carries a jump into another arm.

Before the helpers are emitted, a `goto` whose label heads a short tail is folded
away by copying that tail over the jump.  The copy is emitted once per jump, so a
label reached from many places would repeat its tail as many times as it has
references -- the error epilogue `done:` of a large dispatcher, jumped to from
every failing arm, is reached by 84 jumps, and folding it copied the epilogue 92
times.  A label with more than `_INLINE_MAX_REFS` (8) inbound jumps is therefore
left alone: the label and its `goto`s stay, which is still valid C++, while the
labels with a handful of references are folded as before.

A tail is only copied when the lines under its label form one straight run at a
single indent.  Hex-Rays prints a label that sits inside a statement at column
0, so for such a label the indent of its first line says nothing about the run:
the run is re-baselined as the lines at the label's depth step back.  This is
what folds the last remaining cross-`case` jump of `FUpdateCmdEnabling`
(0x430498): `goto LABEL_88;` in `case 10` reaches a label defined inside the
`case 9` arm, and the re-baselined tail (`SysFreeString(v75);` then
`return ret;`) is copied over the jump, leaving 0 cross-`case` jumps where the
unmodified Hex-Rays text has 1.  Measured on the three targets, the check
assigns each line inside a `switch` the nearest preceding `case`/`default` and
flags a `goto` only when its target label lies inside the same `switch` in a
different arm: `FCreateControl` (0x41c907) 0 before and after,
`CmdFDispatchCommand` (0x510273) 9 raw to 0 rendered over 189 `case`/`default`
labels in 3 switches, `FUpdateCmdEnabling` (0x430498) 1 raw to 0 rendered over
43 labels in 5 switches.

The copied tail is re-indented from the copy's own structure, not from the
observed columns.  `_tail_rel_indents(codes, obs)` walks the copied run with a
frame stack: a line ending in `{` opens a block at its own emitted column, a
control head (`if`/`while`/`for`/`switch`) that does not end in `;` and whose
next line is not exactly `{` opens a single-statement frame, `else` closes that
frame, `}` returns to its frame's column, and lines inside unbalanced
parentheses keep the step they were observed with.  The old rule subtracted
`x["i0"]`, the smallest indent in the run, which left a line one step deeper
than the tail's head at a column no opener of the copy accounts for --
`SysFreeString(v75);` under `LABEL_88` of `FUpdateCmdEnabling` at column 20
while its `return ret;` sat at 18.  Measured over the 222 tails the pass folds
in a 140-function corpus, the frame stack agrees with the previous columns on
215 and changes exactly the seven whose first line was such a stray step, all
by one step of two spaces.

| function | address | lines after render | helpers | switches | arms | cross-`case` `goto` |
|---|---|---|---|---|---|---|
| `CmdFDispatchCommand` | 0x510273 | 1162 | 15 | 3 | 189 | 0 |
| `FCreateControl` | 0x41c907 | 352 | 6 | 0 | 0 | 0 |
| `FUpdateCmdEnabling` | 0x430498 | 962 | 8 | 5 | 43 | 0 |

Each figure is the text of the whole split output (caller plus helpers) after
one full plugin render of the function in `Vb6.exe`, with brace balance 0.

A member function is split the same way: its class cannot be left as a
`::` qualification on the free helper, so it is folded into the helper name
(`CFoo_Bar_partN`), and the object pointer Hex-Rays prints as `this` is renamed
inside the helper (`this_`, or `this__` when the run already uses `this_`).
A constructor is split under a stricter rule.  Its body is largely
straight-line field initialisation, which is exactly the run the pass would
otherwise cut out first, so nothing is extracted from a constructor unless the
region moved holds judgement or loop logic: a constructor whose body holds no
conditional and no loop is left whole, and a candidate run inside a constructor
that has logic elsewhere is only extracted when that run itself holds a `if`,
`else`, `switch`, `while`, `for` or `do`.
See `cppfmt_split.py` for the splitter; it is a sibling helper module of the
Python port (function splitting), loaded the same way as `cppfmt_calls.py` and
holding no entry point of its own.

After every rewrite, the split pass included, the emitted text is parsed as one
C++ translation unit by `cppfmt_clang.check_function` and the diagnostics left
past the generated stub preamble are reported to the output window.  Severity 3
and above (the text would not compile) are listed with their line number in the
emitted function, up to five; lower severities are warnings about the emitted
text (pointer-width casts, string-literal binding) and are only counted, because
printing them would bury the errors.
are only counted.  The same check compares the syntax tree before and after the
rewrite, and reports a call or a function definition the rewrite lost.  The check
is advisory: a missing libclang, or any failure inside the bindings, is printed
and swallowed and the reformatting run continues.  When the stub pass cannot
finish within its wall-clock budget it raises `ClangCheckIncomplete` instead of
returning a partial diagnostic list, and the caller prints
`clang check incomplete: ...` -- an unfinished pass has no usable error list,
since the names clang would still complain about are the ones it never got to
stub.

The stub preamble is built from what clang reports unknown, so it has to make
that text compile without inventing a new problem.  `struct __stub_val` carries
the arithmetic operators the pseudocode writes on values of unknown type: the
pre/post increment and decrement forms, compound assignment (`+=`, `|=` and the
rest, as templates), and the binary operators.  A value stub also converts to
any type through a conversion template, which made a comparison such as
`unsigned int == __stub_val` ambiguous between the built-in candidates, so the
matching non-member operators are declared as well and switched off for a
`__stub_val` operand by a specialization of a small trait.  A data member of a
stubbed class takes the type the symbol table records when that type is
arithmetic (`CmdBar::iEntriesInTBitems` is `int`); the demangled name is matched
once against the mangled symbols, since the type library is not keyed by the
`Class::member` spelling.  Pointer and class members deliberately stay
`__stub_val`: their targets are incomplete types, and giving them their real
type turned every member access on them into a new error.  Assignment
operators are declared as members of the stubbed class in both directions
(`T &operator=(const __stub_val &)` and `T &operator=(__stub_val)`), because
a free-form template `operator=` at namespace scope is not valid C++ and a
member form cannot be supplied by ADL for a class clang has not seen.
The IDA-specific type spellings are macroed away in the preamble rather
than special-cased: `__shifted(type, n)` expands to nothing, which is how
Hex-Rays prints a member reached through an adjusted pointer
(`(struct tagVBTB *__shifted(tagVBTB,8))&CmdBar::rgpmso->...`), and `ADJ(x)`
expands to `(x)`, so such an expression compiles as the plain member access it
means.

The split pass runs inside one render, so no external chunking is needed.
Measured on this binary: `CmdFDispatchCommand` (0x510273) starts at 860 lines
with 3 `switch`es and is emitted as 15 helpers, 1162 lines, in one pass: a
30-line forward-declaration block, a 759-line host that calls the helpers, and
the 368 lines from line 794 to the end that hold the 15 helper blocks (55, 32,
49, 24, 27, 20, 15, 15, 15, 24, 24, 14, 14, 13 and 13 lines, each block being
its provenance comment plus its body: 354 lines in all, joined by 14 blank
separators).  Between the host and the helpers sit 5 lines Hex-Rays itself
emits, a `/* Orphan comments: */` block of 4 lines and a blank.  `FCreateControl`
(0x41c907) starts at 259 lines, holds no `switch` at all, and is emitted as 6
helpers in 352 lines: a 12-line forward-declaration block, a 183-line host, a
blank separator, and 156 lines holding the six helper blocks (40, 23, 28, 17, 13
and 30 lines, 151 lines plus 5 blank separators).  The split grows the text
rather than trading lines: a helper call costs one line in the host while the
moved statements reappear in the helper, so 0x41c907 goes from 259 to 352 lines
and 0x510273 from 860 to 1162.
Both emitted texts pass the plugin's own clang check with 0
severity-3 diagnostics.  0x510273 generates 868 stubs and leaves 13 diagnostics
past the preamble, all severity 2: 6 pointer-to-integer or integer-to-pointer
casts, 4 string literals bound to `wchar_t *`, 2 casts from `short *` to `int`
and 1 goto Microsoft extension.  That goto jumps past the initialisation of a
local declared after it (the host's `int st_partN = ...` declarations), which
clang reports as a Microsoft extension rather than for any switch reason.
0x41c907 generates 31 stubs and leaves 4 diagnostics, all severity 2: 3 of the
same goto-over-initialisation kind and 1 cast to `unsigned int` from
`_msotcr *`.  Neither emitted text contains a `goto` that crosses a `case`
boundary.  0x510273 carries 132 code `goto`s, 130 of them inside `switch`
bodies and 2 outside: the 130 are 109 `done`, 16 `LABEL_53` and 5 `LABEL_49`,
the 2 are a `done` from the host and a `LABEL_8` inside helper `part1`.  All
four labels are defined outside every `switch`, and the only labels defined
inside a `switch` body are its three `default:` labels, so no `goto` enters a
switch body or jumps from one arm to a sibling.  The switches sit at rendered
lines 90, 466 and 529, the last two nested inside the first; 189 printed labels
fold into 102 arms, 69 in the outer switch and 6 and 27 in the nested ones.

The remaining diagnostics are properties of the decompiled text, not of the stub
preamble, and are left reported rather than suppressed: the casts come from
Hex-Rays printing a handle test as `(int)hr < 0` on a `const void *`, and the
`wchar_t *` literal assignment is how the decompiler prints a store into a
string field.  Reporting them keeps the check honest; hiding a severity would
hide a real defect of the same class.

Three preamble rules keep the generated text parseable:

  * Name shadowing: when a generated struct body declares a member with the
    same name as its type (`HHOOK HHOOK;`, `T T;`), each *later* use of the name
    inside that same body is written `::Name` so it still resolves to the type.
    The rule is class-scope only: it tracks brace and paren depth and never
    rewrites an outside or an unnamed vtable parameter.
  * Nested typedef splice: a member whose type the owner's own declaration
    spells `Owner::member` is spliced as `typedef __stub_val member;`, not as
    `static T member;`, because the qualified spelling is a syntax error inside
    the owner's body.
  * Typedef versus `struct` spelling: `_fix_elaboration` rewrites `struct TAG`
    to `TAG` wherever a `typedef ... TAG` exists, so no field is spelled
    `struct VARIANT` after `typedef struct tagVARIANT VARIANT;`.  A `typedef`
    whose source is itself a `typedef` alias emits the underlying
    `typedef struct TAG SRC;` first, which is why `typedef VARIANT VARIANTARG;`
    is preceded by `typedef struct tagVARIANT VARIANT;`.

Implementation notes, including the documented deviations from the C++ source,
are in the module docstring at the top of `hexrays_cpp_reformatter.py`.