修改来自 https://github.com/ZeroSkill1/HexRays-CppFormatter

# HexRays-CppFormatter (Python port)

Entry point: `hexrays_cpp_reformatter.py` (IDA 9.5+ plugin).
`hexrays_cpp_reformatter.cpp` is the upstream C++ original, kept for reference;
IDA does not load it.  `cppfmt_calls.py` is a helper module of the Python port
(method-call spelling and named casts), and `cppfmt_split.py` (function
splitting); neither holds an entry point of its own.

## Dependencies

No third-party packages. The plugin only uses modules bundled with IDA Pro
(IDA's embedded Python 3.11):

    re            (stdlib)
    ida_name, ida_hexrays, ida_idaapi, ida_kernwin,
    ida_lines, ida_nalt, ida_typeinf

So `ida-plugin.json` keeps `"pythonDependencies": []` empty; nothing needs to be
installed in the conda `ida` environment.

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
* function splitting - a function whose body has heavy nested `if` structure,
several `return` exits and/or a long block of local declarations is cut into
several functions, with *logically simple* results as the primary criterion.
Each extracted region becomes a `static int <name>_partN(...)`-style helper
(`int __cdecl`), placed after the caller, that returns a status code:
`0` to continue, and one action code per distinct exit of the moved region.
The caller then dispatches on that code with a flat run of one-line tests
(`if ( st_partN == 1 ) return 0;`, `if ( st_partN == 2 ) goto L;`).  Locals
used only inside the region move into the helper; locals shared with the rest
of the function are passed by value (scalars read-only) or by reference
(`T &x`, `T (&x)[N]`, pointers as `T *&x`).  A `goto` that only falls through
to the label printed on the very next line is dropped.  A region is only
extracted when it is *calm on its own*: fewer than `HOT_LINES` statements,
brace nesting under `INDENT_LIMIT` and fewer than `HOT_RETURNS` exits, so the
helper that appears is simple regardless of how hot the caller still is.  When
no calm region is left the pass stops instead of moving the complexity into a
helper.  The same three limits are then re-applied to the emitted helper text,
which is longer than the run it was cut from (the declarations that move in and
the status `return`s that replace the `goto`s are not in the run), and a
candidate whose helper would exceed any of them is dropped like any other.
helper.  A member function is split the same way: its class cannot be left as a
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

Implementation notes, including the documented deviations from the C++ source,
are in the module docstring at the top of `hexrays_cpp_reformatter.py`.