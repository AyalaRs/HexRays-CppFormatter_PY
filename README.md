修改来自 https://github.com/ZeroSkill1/HexRays-CppFormatter

# HexRays-CppFormatter (Python port)

Entry point: `hexrays_cpp_reformatter.py` (IDA 9.5+ plugin).
`hexrays_cpp_reformatter.cpp` is the upstream C++ original, kept for reference;
IDA does not load it.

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
* `new` expressions - the `operator new` / `if (v == nullptr) goto` / ctor call
expansion is collapsed to `v = new T(args);`, and the dead label plus the
temporary's declaration are removed;
* factory-function call arguments (per-call argument rewriting).

Implementation notes, including the documented deviations from the C++ source,
are in the module docstring at the top of `hexrays_cpp_reformatter.py`.