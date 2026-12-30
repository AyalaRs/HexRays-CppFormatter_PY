"""Hex-Rays C++ Reformatter (IDAPython port).

Behaviour-preserving Python port of ``hexrays_cpp_reformatter.cpp`` (C++ v1.2).

The plugin rewrites non-virtual C++ call expressions in the Hex-Rays
pseudocode view from the "C with dots" spelling that IDA emits, e.g.::

    CMsoControl::CMsoControl(this, a2, a3, a4);

into the equivalent C++ member-call spelling::

    this->CMsoControl(a2, a3, a4);

It does this by reordering the already-printed pseudocode text: the address
colour tags (``\\x01(`` + 16 hex digits) that IDA emits for every tree item are
used as anchors to locate the function name, the call expression, and the
first argument, and the line is then rebuilt in member-call order.  No ctree
node is mutated and nothing is re-printed by Hex-Rays; only the text lines of
``cfunc_t::sv`` are rewritten (see :func:`callback`).

Port notes
----------

``qstring::substr(a, b)``
    The C++ source calls ``substr`` with two offsets in the style of a
    half-open range.  No IDA SDK headers are installed, so the exact
    semantics cannot be read off; this port consistently reads
    ``substr(a, b)`` as the Python slice ``[a:b]`` (start inclusive, end
    exclusive), i.e. ``s[a:b]``.  Every call site in the original has been
    checked to behave as intended under that reading.

Documented deviations from the C++ source
    The port is line-for-line equivalent to the C++ except for a small set
    of places where the original does not do what its comments say, or where
    the IDAPython API differs.  Each is marked with a ``DEVIATION`` comment
    at the site; the list is:

    1. Multiline bounds guard (C++ line 239).  ``if (lineidx - 1 >
       func->sv.size() + 1)`` is an unsigned underflow and can never be true,
       so the guard is dead code.  The port uses the intended check
       ``if lineidx + 1 >= sv.size(): break``.
    2. ``qstring::remove`` with a bad length (C++ lines 267 and 479).
       ``remove(pos, pos + pos + len - 2)`` computes an end offset where an
       end offset is not what ``remove`` takes.  The port does what the
       comments describe: trim a trailing ``<...>`` template suffix with a
       slice, and drop a multiline first argument's trailing comma with
       ``farg[:comma_idx]``.
    3. ``funcname_start`` (C++ line 256).  The original assumes the demangled
       name colour tag sits exactly two chars after the function's address
       tag (``func_start + 18 + 2``).  Emitted lines place the tag at
       ``func_start + 20`` only when there is no intervening colour tag; on
       lines that have one (verified live) the name starts later.  With
       ``STRICT_CPP_OFFSET = False`` (default) the port scans forward from
       ``func_start + 18`` for the DEMNAME start tag and skips the line if it
       is absent.  Set ``STRICT_CPP_OFFSET = True`` for the literal C++
       arithmetic.
    4. ``treeitems.index(node)`` (C++ lines 177-182, 517).  ``index`` is a
       field of ``citem_t`` in the IDAPython API, not a lookup method, so the
       node's own ``.index`` is used.
    5. ``func->sv.erase(&func->sv.at(i))`` (C++ line 604).  ``strvec_t`` is
       not erase-by-value here; the port shifts the tail down and resizes the
       vector by one, which was verified to be equivalent.
    6. ``get_tinfo(&t, ea)`` (C++ line 504) and ``t.print(&s)`` (line 299):
       ``ida_nalt.get_tinfo(ida_typeinf.tinfo_t(), ea)`` and
       ``tinfo_t._print()``.
    7. ``citem_t`` / ``carglist_t`` element access (C++ lines 122, 440).
       Elements of ``cfunc_t.treeitems`` yield a ``citem_t``; ``.cexpr`` is
       the expression view, and elements of ``expr.a`` are ``carg_t``, which
       expose ``.op``, ``.index``, ``.type``, ``.x`` and ``.cexpr`` directly.
    8. ``ctree_visitor_t`` (C++ line 99).  Python visitors are subclasses
       that call ``ctree_visitor_t.__init__(self, CV_FAST)`` and override
       ``visit_expr``.
    9. ``std::from_chars`` (C++ line 434).  Replaced by ``int(addr, 16)`` and
       a ``ValueError`` handler; the diagnostic keeps the original
       ``%08X: ... %d %ld %ld`` shape with ``ec`` 0 on success, 1 on a
       malformed address.
    10. ``cfunc_t::sv`` is not reachable from Python; the pseudocode vector is
        obtained with ``cfunc_t.get_pseudocode()``, which must be called
        *before* ``treeitems`` is touched (the other order raises).  The
        vector returned is the same storage the cfunc prints from, so the
        in-place edits are what the user ends up seeing.
    11. ``info(...)`` becomes ``ida_kernwin.msg(...)``.
    12. Plugin entry timing (C++ lines 663-670, 680-691).  IDA 9.5 calls the
        scripted plugin's ``init()`` during its startup plugin scan, before
        the Hex-Rays decompiler can be initialised, so
        ``init_hexrays_plugin()`` returns False there.  Returning ``None``, as
        the C++ does, leaves IDA without a plugin object, and the first menu
        invocation then fails with "The input object does not have a callable
        method called 'run'".  The port therefore always returns a
        ``plugin_ctx_t`` from ``init()``, records Hex-Rays initialisation in a
        context flag (also consulted by ``__del__`` before
        ``term_hexrays_plugin()``), and retries ``init_hexrays_plugin()``
        lazily in ``run()``.  ``cppfmt_plugin_t.run()`` forwards to the same
        context in case IDA dispatches the command to the plugin_t object.
        Init/toggle behaviour is unchanged once the decompiler is available.
    13. ``new`` expression restoration (no C++ counterpart; see
        :func:`_restore_new_expressions`).  Hex-Rays prints ``p = (T *)operator
        new(n, ...)``, ``if ( p == nullptr ) goto LABEL_k`` and
        ``res = (R *)T::T(p, ...)`` as three statements; they are collapsed into
        ``res = new T(args);``.  Three details of the port:
        * an item's printed address tag carries ``citem_t.index``, not its
          position in ``treeitems``, and a labelled statement reports
          ``index == -1`` (so it prints no address tag at all); the tag
          collector indexes by ``node.index`` and drops negative ones;
        * the null branch assigns the *result* variable, not the temporary, so
          the label's statement is recognised as an assignment of a null
          constant rather than an assignment of the temporary;
        * the label line is removed only when no remaining ``goto`` targets it,
          and a temporary's declaration only when its name then occurs exactly
          once in the text and that line is a bare declaration - the trailing
          ``// eax`` Hex-Rays appends is ignored, and a name reused later is
          kept.

    14. ``_restore_new_expressions`` ordering (no C++ counterpart).  The pass
        runs in :func:`callback` before the per-call rewriting, so the
        constructor call it folds away is not rewritten into a member call; the
        emitted line is plain text, not tagged ctree output.
    15. ``delete`` expression restoration (no C++ counterpart; see
        :func:`_restore_delete_expressions`).  Hex-Rays prints ``delete p``
        as ``if ( p != nullptr ) { T::~T(p); operator delete(p); }``.  The
        pair of calls is folded into ``delete p;``, and the guard is dropped
        when it is nothing but the null test, or reduced to its other operand
        when the null test is one conjunct of ``&&``.  When that other conjunct
        still mentions the tested pointer (``if ( v8 != nullptr && !InitPx(v8) )``)
        the guard is kept as it stands and only the two calls are folded -
        dropping the test would let ``InitPx`` run on a null pointer.  Details:
        * the destructor is called on the object while ``operator delete``
          takes the pointer variable that holds it, so the two arguments are
          compared with casts stripped, and a variable's incoming assignments
          are consulted when the destructor's operand is a dereference of a
          member;
        * the pass runs before the per-call rewriting (like ``new``), so the
          destructor call it folds away is not rewritten into a member call,
          and a guard that carries further statements keeps its braces and
          only loses the two calls;
        * guard and argument text is rendered with ``cexpr.dstr()`` because
          ``print1`` prints a virtual callee in its mangled form.
        * a label line (``LABEL_14:``) carries no address tag, so it belongs
          to no statement's line set and an erase range would silently
          swallow it.  When a ``goto`` that survives still targets a label
          inside the erase set, the fold is refused: the two calls are not
          one indivisible unit, and the jump may land between them
          (0x3074ef9b has ``LABEL_14:`` between the destructor call and
          ``operator delete(v8)``).  See :func:`_label_name` and
          :func:`_targeted_labels`.
    16. method call spelling and named cast keywords (no C++ counterpart; see
        :func:`cppfmt_calls.normalize_method_calls` and
        :func:`cppfmt_calls.normalize_casts`).  Both passes work on the text
        only.  A call through the vtable pointer is detected by type, not by
        name: the member reached by the callee's last hop is looked up in the
        vtable block (a udt whose members are function pointers) that the
        chain starts from, and the class relationship is likewise read off the
        vtables - two object types are in one inheritance relation when one
        vtable block contains the other, which is all the database records for
        these interface types.  The relation is tested on printed type
        spellings, since ``tinfo_t`` instances from different sources do not
        compare equal; no type is converted.  The receiver is the first node
        of the hop chain that is not a vtable block or a pointer to one, and
        the operator is ``->`` or ``.`` according to whether that receiver is a
        pointer.  The implicit ``this`` is printed as the first argument, so
        when the argument list matches the member's prototype exactly, that
        prototype's first parameter carries ``FAI_HIDDEN``, and the argument is
        an object of the vtable's class (or the caller is a vtable holder), the
        argument is moved into the receiver position instead of repeated; when
        that argument is itself a cast between the related classes the cast is
        dropped as redundant.  For the casts, only a pointer target is
        rewritten: an inheritance conversion becomes ``static_cast<>``, any
        other pointer conversion and a pointer made from an integer become
        ``reinterpret_cast<>``, and a cast to a non-pointer type (the ``(char)``
        narrowing that Hex-Rays prints) is left as it is.  The emitted keyword
        and parentheses carry colour tags; the angle brackets of
        ``static_cast<...>`` are plain text, since IDA has no colour code for
        them.  Both passes are idempotent: a call or cast whose original text
        is no longer on its line is skipped, so a second run changes nothing.

Added passes (beyond the C++ source)
    Five passes restore standard C++ spellings that Hex-Rays prints in its own
    lowered form.  All edit only the ``sv`` text, like :func:`callback`:

    * constructor initializer lists (:func:`_restore_ctor_initializers`).  A
      base-class constructor call printed as the first statement of a
      constructor is folded into ``: Base(args)`` before the opening brace.
    * ``new`` expressions (:func:`_restore_new_expressions`).  The
      ``operator new`` / ``if ( v == nullptr ) goto`` / constructor-call
      expansion is collapsed back into ``v = new T(args);``, and the pieces
      the fold leaves behind (the label line, the temporary's declaration)
      are removed (see DEVIATION 13).

    * ``delete`` expressions (:func:`_restore_delete_expressions`).  The
      ``T::~T(p)`` / ``operator delete(p)`` pair inside a null-test guard is
      collapsed back into ``delete p;`` (see DEVIATION 15).
    * method call spelling (:func:`cppfmt_calls.normalize_method_calls`).  A
      virtual call printed through the vtable pointer
      (``this->lpVtbl->def.PpvClientGet(this)``) is folded back into member
      call spelling (``this->PpvClientGet()``), with the receiver taken from
      the vtable hop chain and the implicit first argument promoted into the
      receiver position (see DEVIATION 16).  The helper module
      ``cppfmt_calls.py`` holds this pass and the next one.

    * named cast keywords (:func:`cppfmt_calls.normalize_casts`).  The casts
      Hex-Rays prints in C style are rewritten as ``static_cast<>`` when the
      conversion is between two classes in an inheritance relation and as
      ``reinterpret_cast<>`` for any other pointer conversion (see
      DEVIATION 16).
The plugin itself (callback plumbing, enable/disable toggle, PLUGIN entry) is
at the bottom of the file and matches C++ lines 615-691.
"""

import re

import ida_name
import ida_hexrays
import ida_idaapi
import ida_kernwin
import ida_lines
import ida_nalt
import ida_typeinf

try:
    import cppfmt_calls
except ImportError:
    # the plugin is loaded under a mangled module name, so fall back to
    # loading the sibling helper module by path
    import importlib.util
    import os

    _spec = importlib.util.spec_from_file_location(
        "cppfmt_calls",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "cppfmt_calls.py"),
    )
    cppfmt_calls = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(cppfmt_calls)

# the split pass lives in its own sibling module, loaded the same way
try:
    import cppfmt_split
except ImportError:
    import importlib.util
    import os

    _spec = importlib.util.spec_from_file_location(
        "cppfmt_split",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "cppfmt_split.py"),
    )
    cppfmt_split = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(cppfmt_split)


# the clang pass (stub generation and the syntax check) is optional: the
# plugin still reformats when libclang is not installed, it just cannot
# verify its output, so an import failure leaves cppfmt_clang as None.
cppfmt_clang = None
try:
    import cppfmt_clang
except ImportError:
    try:
        import importlib.util
        import os

        _spec = importlib.util.spec_from_file_location(
            "cppfmt_clang",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "cppfmt_clang.py"),
        )
        cppfmt_clang = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(cppfmt_clang)
    except Exception:
        cppfmt_clang = None

# --- tuning -----------------------------------------------------------------

#: Use the literal C++ arithmetic for the function-name offset
#: (``func_start + addrtag_len() + 2``).  See deviation 3 in the module
#: docstring: the real Hex-Rays output in this build puts the DEMNAME tag
#: elsewhere, so keeping this False is what makes the plugin actually rewrite
#: lines.
STRICT_CPP_OFFSET = False

#: Length of an address colour tag: ``\x01(`` plus 16 hex digits.
ADDRTAG_LEN = 18

#: Length of a two-byte colour tag (``\x01`` or ``\x02`` + colour code).
CTAG_LEN = 2

#: Colour codes taken from IDA's own line-layout constants, so the port tracks
#: whatever IDA emits.
COLOR_SYMBOL = ida_lines.COLOR_SYMBOL
COLOR_DEMNAME = ida_lines.COLOR_DEMNAME
COLOR_KEYWORD = ida_lines.COLOR_KEYWORD
COLOR_HIDNAME = ida_lines.COLOR_HIDNAME
COLOR_ADDR = ida_lines.COLOR_ADDR
COLOR_ON = ida_lines.COLOR_ON
COLOR_OFF = ida_lines.COLOR_OFF


# --- colour / address tag helpers (C++ lines 38-70) -------------------------

def _tag_char(c):
    """A tag byte, given either as the one-char string or its code."""
    return c if isinstance(c, str) else chr(c)


def make_ctag(c0, c1):
    """Two-char colour tag: a control char plus the colour code."""
    return _tag_char(c0) + _tag_char(c1)


def make_ctag_str(color, s):
    """Wrap ``s`` in a colour start tag and a matching end tag."""
    return (
        make_ctag(COLOR_ON, color)
        + s
        + make_ctag(COLOR_OFF, color)
    )


def make_addrtag():
    """The start tag that introduces an item's ctree address."""
    return make_ctag(COLOR_ON, COLOR_ADDR)


def make_addr(index):
    """Full address tag for a ctree item index: ``\\x01(`` + 16 hex digits."""
    return make_addrtag() + "%016X" % (index & 0xFFFFFFFFFFFFFFFF if index >= 0 else 0)


def addrtag_len():
    """Length of :func:`make_addr` output (2 tag bytes + 16 hex digits)."""
    return ADDRTAG_LEN


# --- cast skipping (C++ lines 72-96) ----------------------------------------

def skip_cast(line, cast_startoffs, out_prefix_expr=None, out_cast_expr_len=None):
    """Advance past a ``(type)expr`` cast, collecting the cast text.

    ``line`` is the pseudocode line.  ``cast_startoffs`` is the offset of the
    cast's address tag.  The cast expression is written into
    ``out_prefix_expr`` (a one-item list used as an out-parameter, or None)
    and its length into ``out_cast_expr_len`` (likewise).

    Returns the new ``cast_startoffs`` (the C++ signature takes it by
    reference; in Python the advanced value is returned).

    Note: the type part ``(type)`` is only printed by Hex-Rays when the user
    has not disabled casts, so the visible part is checked for before it is
    folded in.
    """
    visible_cast_begin = make_ctag_str(COLOR_SYMBOL, "(") + make_ctag(COLOR_ON, COLOR_HIDNAME)
    visible_cast_end = make_ctag(COLOR_OFF, COLOR_HIDNAME) + make_ctag_str(COLOR_SYMBOL, ")")

    # grab the ctree addr of the cast first
    cast_expr = line[cast_startoffs:cast_startoffs + addrtag_len()]

    visible_cast_startidx = cast_startoffs + addrtag_len()

    # the user might disable casts, in which case the visible (type) part of
    # (type)var is not shown.  if it is visible, we need to include the
    # (type) in the cast expression for later.
    if line.find(visible_cast_begin, visible_cast_startidx) == visible_cast_startidx:
        cast_endidx = line.find(visible_cast_end, visible_cast_startidx)
        if cast_endidx != -1:
            cast_endidx += len(visible_cast_end)
            cast_expr += line[visible_cast_startidx:cast_endidx]

    # advance farg to the var part of (type)var
    cast_startoffs += len(cast_expr)
    if out_prefix_expr is not None:
        out_prefix_expr[0] += cast_expr
    if out_cast_expr_len is not None:
        out_cast_expr_len[0] = len(cast_expr)
    return cast_startoffs


# --- call records (C++ lines 25-34) -----------------------------------------

class CallRecord(object):
    """One ``cot_call`` found by :class:`CallFinder`."""

    __slots__ = (
        "call", "funcexpr_ctidx", "callobj", "func_ctidx",
        "first_arg", "farg_ctidx", "second_arg", "second_arg_ctidx",
    )

    def __init__(self, call, callobj, first_arg, second_arg):
        self.call = call
        self.callobj = callobj
        self.first_arg = first_arg
        self.second_arg = second_arg
        self.funcexpr_ctidx = -1
        self.func_ctidx = -1
        self.farg_ctidx = -1
        self.second_arg_ctidx = -1


class CallFinder(ida_hexrays.ctree_visitor_t):
    """Collect every ``cot_call`` whose callee is a plain ``cot_obj``.

    These are the non-virtual calls the reformatter knows how to rewrite;
    virtual calls go through ``cot_memref``/``cot_memptr`` and are skipped
    (the C++ source has that branch commented out).
    """

    def __init__(self):
        # DEVIATION 8: Python visitors are subclasses that call the base
        # constructor themselves.
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.nonvirtual_calls = []

    def visit_expr(self, expr):
        if expr.op != ida_hexrays.cot_call:
            return 0

        callobj = expr.x
        args = expr.a

        if callobj.op == ida_hexrays.cot_obj:
            first_arg = args[0] if args.size() else None
            second_arg = args[1] if args.size() >= 2 else None
            self.nonvirtual_calls.append(
                # DEVIATION 7: citem_t/tinfo element access
                CallRecord(expr.cexpr, callobj.cexpr, first_arg, second_arg)
            )
        elif callobj.op in (ida_hexrays.cot_memref, ida_hexrays.cot_memptr):
            # virtual call - the C++ source deliberately does nothing here
            pass

        return 0


# --- the reformatter itself (C++ lines 98-613) ------------------------------

def _tinfo_print(t):
    """Render a tinfo_t the way ``tinfo_t::print`` does, or '' on failure."""
    try:
        # DEVIATION 6: tinfo_t::print replaces t.print(&s)
        return t._print()
    except Exception:
        return ""


def _parse_addr_hex(addr):
    """Parse the 16 hex digits of an address tag.
    Returns ``(errc, value)`` mirroring ``std::from_chars``; ``errc`` is 0 on
    success and 1 on a malformed address.
    """
    try:
        return 0, int(addr, 16)
    except ValueError:
        return 1, 0

def callback(func):
    """Reformat non-virtual C++ calls in one function's pseudocode.

    ``func`` is a ``cfunc_t``.  The pseudocode vector is edited in place;
    returns 0 (the ctree visitor convention).
    """
    # make sure the pseudocode text exists and is populated before we touch
    # treeitems (accessing treeitems first raises "out of bounds access")
    # DEVIATION 10: cfunc_t::sv is reached via get_pseudocode()
    sv = func.get_pseudocode()

    # keep the text as it was printed, so the clang pass at the exit can
    # compare the syntax tree before and after the rewrite
    before_text = _plain_pseudocode(sv)

    # --- constructor initializer lists (added pass) ---
    # Runs before the per-call rewriting so the base constructor call is folded
    # into the member initializer list instead of being rewritten into a
    # member-call statement in the body.
    _restore_ctor_initializers(func, sv)

    # --- new expressions (added pass) ---
    # Collapse Hex-Rays' operator-new / null-test / constructor expansion back
    # into "v = new T(args);" before the per-call rewriting, so the
    # constructor call it folds away is not rewritten as a member call.
    _restore_new_expressions(func, sv)

    # --- delete expressions (added pass) ---
    # Same ordering reason as the new-expression pass: the destructor call the
    # collapse removes must not be rewritten into a member-call statement.
    _restore_delete_expressions(func, sv)

    # --- method call spelling (added pass) ---
    # A virtual call printed through the vtable pointer is folded back into
    # member-call spelling.  Runs after the passes above so the calls they
    # fold away are already gone, and before the per-call rewriting below.
    cppfmt_calls.normalize_method_calls(func, sv)

    # --- named cast keywords (added pass) ---
    # Runs last, so casts inside text the passes above produced are included.
    cppfmt_calls.normalize_casts(func, sv)

    # --- argument name annotations (added pass) ---
    # Hex-Rays prefixes an argument it cannot print as a plain value with its
    # name and a colon, carried by pseudo address tags.  The text can never
    # compile, and the per-call rewriting below rebuilds lines from address tag
    # arithmetic, so the annotations are dropped here, before it runs.
    cppfmt_calls.normalize_named_args(func, sv)

    # --- heavy-function splitting (added pass) ---
    # Runs last, because it rewrites the printed text: the address tags the
    # per-call rewriting below relies on must already have been consumed.
    # Both exits of this function call it.

    finder = CallFinder()
    finder.apply_to(func.body, None)
    nonvirtual_calls = finder.nonvirtual_calls

    if not nonvirtual_calls:
        _split_heavy_function(func, sv)
        _normalize_member_header_pass(func, sv)
        _check_emitted_function(func, sv, before_text)
        return 0

    # remember where each piece of the call lives in the treeitems vector;
    # the address tags in the printed line are keyed by these indices
    for call in nonvirtual_calls:
        # DEVIATION 4: node.index replaces treeitems.index(node)
        call.funcexpr_ctidx = call.call.index
        call.func_ctidx = call.callobj.index
        if call.first_arg is not None:
            call.farg_ctidx = call.first_arg.index
        if call.second_arg is not None:
            call.second_arg_ctidx = call.second_arg.index

    # just do the last call for now
    for lc in nonvirtual_calls:
        if lc.first_arg is None and lc.second_arg is None:
            # if it's not a call involving an object, we exit
            continue

        lineidx = 0
        while lineidx < sv.size():
            curline = sv[lineidx].line
            is_multiline = False
            nextline = None

            func_ctreeaddr = make_addr(lc.func_ctidx)
            farg_ctreeaddr = make_addr(lc.farg_ctidx)
            funcexpr_ctreeaddr = make_addr(lc.funcexpr_ctidx)

            # points to address tag of call expression beginning
            funcexpr_start = curline.find(funcexpr_ctreeaddr)
            # points to address tag of function
            func_start = curline.find(func_ctreeaddr)
            # points to address tag of final component of first argument
            # NOTE: points to nl if is_multiline
            farg_start = curline.find(farg_ctreeaddr)

            is_multiline = False

            # in all cases, it is mandatory for funcexpr & func to be on one line
            if funcexpr_start == -1 or func_start == -1:
                lineidx += 1
                continue

            # farg on the other hand can be on the next line as part of a
            # multi line printed funcexpr
            if farg_start == -1:
                # DEVIATION 1: the C++ guard is dead code; this is the
                # intended bounds check.
                if lineidx + 1 >= sv.size():
                    break

                # otherwise farg_start points to lineidx + 1 (!)
                nextline = sv[lineidx + 1].line
                farg_start = nextline.find(farg_ctreeaddr)
                if farg_start != -1:
                    is_multiline = True
                    # msg("found multiline funcexpr\n")

            # -- begin area that doesn't care about multiline --

            # points to color start tag of function
            funcname_begin_color_tag = func_start + len(func_ctreeaddr)
            if STRICT_CPP_OFFSET:
                # literal C++ arithmetic
                funcname_start = funcname_begin_color_tag + CTAG_LEN
            else:
                # DEVIATION 3: locate the DEMNAME start tag instead of
                # assuming it is exactly two chars after the address tag
                demtag = make_ctag(COLOR_ON, COLOR_DEMNAME)
                dem_pos = curline.find(demtag, funcname_begin_color_tag)
                if dem_pos == -1:
                    lineidx += 1
                    continue
                funcname_start = dem_pos + CTAG_LEN

            # points to end of function name / start of end color tag
            funcname_end = curline.find(make_ctag(COLOR_OFF, COLOR_DEMNAME), funcname_start)
            if funcname_end == -1:
                lineidx += 1
                continue

            # full function name, should be namespaces::class::function
            full_funcname = curline[funcname_start:funcname_end]
            post_part = ""

            # detect function templates, currently only nmsp::cls::func<...>(...)
            # is supported, to reformat into func<...>(...)
            anglebracket_begin = full_funcname.find("<")
            if anglebracket_begin != -1:
                post_part = full_funcname[anglebracket_begin:]
                # DEVIATION 2: the C++ remove() call is malformed; a slice is
                # what the comment describes
                full_funcname = full_funcname[:anglebracket_begin]

            splits = full_funcname.split("::")

            # function part of namespaces::class::function
            actual_funcname = full_funcname

            if len(splits) >= 2:
                actual_funcname = splits[-1]
            else:
                # function name is not in the expected format, we exit
                break

            # get the namespaces::class part
            wanted_farg_type = "::".join(splits[:-1])

            actual_farg_type = lc.first_arg.type
            if actual_farg_type.is_ptr():
                ptrtypedata = ida_typeinf.ptr_type_data_t()
                actual_farg_type.get_ptr_details(ptrtypedata)
                if ptrtypedata.obj_type.is_ptr():
                    # no support for double pointers.
                    break
                actual_farg_type = ptrtypedata.obj_type

            actual_farg_type_str = _tinfo_print(actual_farg_type)

            # it is possible that the pointer type we're passing (aka
            # actual_farg_type) is a derivative class of the wanted class.
            # meaning we need to know what base classes there are for it
            farg_type_is_matching_derivative = False
            has_inner = False
            if actual_farg_type.is_cpp_struct():
                # requirement is __cppobj because only those can be derivatives
                udt_typedata = ida_typeinf.udt_type_data_t()
                actual_farg_type.get_udt_details(udt_typedata)
                # it's possible for there to be multiple levels of inheritance,
                # which needs to be accounted for
                while True:
                    for udt in udt_typedata:
                        if udt.is_baseclass():
                            t = _tinfo_print(udt.type)
                            if t == wanted_farg_type:
                                farg_type_is_matching_derivative = True
                                break

                            inner_typedata = ida_typeinf.udt_type_data_t()
                            udt.type.get_udt_details(inner_typedata)
                            if inner_typedata.size() and inner_typedata[0].is_baseclass():
                                udt_typedata = inner_typedata
                                has_inner = True
                                break

                    if not has_inner:
                        break
                    else:
                        has_inner = False

            if actual_farg_type_str != wanted_farg_type and not farg_type_is_matching_derivative:
                # type matches neither directly nor indirectly (through a
                # baseclass).  we exit.
                break

            actual_funcname += post_part

            # -- end area that doesn't care about multiline --

            if not is_multiline:
                # if `this` is obj->x->y...
                # lc.first_arg would point to `y`
                # we need to go back.
                farg_start = (
                    funcexpr_start
                    + len(funcexpr_ctreeaddr)
                    + len(make_ctag_str(COLOR_SYMBOL, "("))
                )
            else:
                # for multiline, we can just find the first addr tag
                farg_start = nextline.find(make_addrtag()) - 1

            farg_line = nextline if is_multiline else curline

            # contains the (type) part of (type)var, and a deref operator (*)
            # if applicable
            prefix_expr = [""]

            # contains a [0] for cases where a function is called on the first
            # element of an array
            suffix_expr = ""

            force_obj = False

            if lc.first_arg.op == ida_hexrays.cot_ptr:  # *x
                deref_type = ida_typeinf.ptr_type_data_t()
                lc.first_arg.type.get_ptr_details(deref_type)
                if not deref_type.obj_type.is_ptr():
                    force_obj = True
                deref_part = farg_ctreeaddr + make_ctag_str(COLOR_SYMBOL, "*")
                if farg_line.find(deref_part, farg_start) != farg_start:
                    # DEVIATION 11: info() -> ida_kernwin.msg()
                    ida_kernwin.msg(
                        "%08X: could not decode pointer deref expression\n" % lc.call.ea
                    )
                    break

                prefix_expr[0] += farg_line[farg_start:farg_start + len(deref_part)]
                farg_start += len(deref_part)
                lc.first_arg = lc.first_arg.x

            # if farg is a cast, we need to undo the cast, and grab the cast expression
            if lc.first_arg.op == ida_hexrays.cot_cast:
                farg_start = skip_cast(farg_line, farg_start, out_prefix_expr=prefix_expr)

            # NOTE: not for multiline
            arg_sep = ""
            # NOTE: not for multiline
            post_farg = 0

            farg_end = 0

            paren_begin = make_ctag_str(COLOR_SYMBOL, "(")
            paren_end = make_ctag_str(COLOR_SYMBOL, ")")

            if not is_multiline:
                # for single-line calls, the end of farg is either:
                # - the comma for the next arg; OR
                # - the ending parenthesis of the function call

                arg_sep = (
                    # look for ", " when there is at least a second arg
                    make_ctag_str(COLOR_SYMBOL, ",") + " " if lc.second_arg is not None
                    # otherwise just look for the ending parenthesis
                    else make_ctag_str(COLOR_SYMBOL, ")")
                )

                farg_end = farg_line.find(arg_sep, farg_start)

                # we have additional parenthesis at the beginning of farg, in
                # cases like when farg is complex enough to require the
                # parentheses, e.g. (x + 4).Something();
                # mostly occurs in cases of stack reuse and/or weird casts

                if farg_line.find(paren_begin, farg_start) == farg_start:
                    ok = True
                    paren_find_fargtmp_idx = farg_start

                    while True:
                        # cast parenthesis   = addr tag (cot_cast) + "("
                        # normal parenthesis = just "(" without anything in front
                        if farg_line.find(paren_begin, paren_find_fargtmp_idx) == paren_find_fargtmp_idx:
                            paren_find_fargtmp_idx += len(paren_begin)
                            continue

                        if (
                            farg_line.find(make_addrtag(), paren_find_fargtmp_idx) == paren_find_fargtmp_idx
                            and farg_line.find(paren_begin, paren_find_fargtmp_idx + addrtag_len())
                            == paren_find_fargtmp_idx + addrtag_len()
                        ):
                            addr = farg_line[paren_find_fargtmp_idx + 2:paren_find_fargtmp_idx + addrtag_len()]
                            # DEVIATION 9: from_chars -> int(addr, 16)
                            errc, ctree_idx = _parse_addr_hex(addr)
                            if errc != 0 or ctree_idx >= func.treeitems.size():
                                # DEVIATION 11: info() -> ida_kernwin.msg()
                                ida_kernwin.msg(
                                    "%08X: could not reformat parenthesis expression as call argument: %d %ld %ld\n"
                                    % (lc.call.ea, errc, ctree_idx, func.treeitems.size())
                                )
                                ok = False
                                break
                            cur_part = func.treeitems[ctree_idx]
                            if cur_part.op == ida_hexrays.cot_cast:
                                paren_find_fargtmp_idx = skip_cast(farg_line, paren_find_fargtmp_idx)
                            else:
                                paren_find_fargtmp_idx += len(paren_begin)
                            continue

                        # if we end up here, we found neither a normal nor cast
                        # parenthesis.  paren_find_fargtmp_idx points to the
                        # innermost char after all possible parens, e.g. for
                        # `((int)X` it would point to X, at which case, all we
                        # have to do is seek to the end of the *first* type of
                        # parenthesis, starting at paren_find_fargtmp_idx.
                        if ok:
                            farg_end = farg_line.find(paren_end, paren_find_fargtmp_idx) + len(paren_end)
                        break

                if lc.second_arg is None and farg_line.find("ADJ", farg_start) != -1:
                    # because ADJ has its own closing parenthesis, we need to
                    # skip that to find the ending parenthesis in order to get
                    # to the end of the first argument
                    farg_end = farg_line.find(arg_sep, farg_end + len(arg_sep))
                post_farg = farg_end + len(arg_sep)
            else:
                # for multiline calls, the end of farg is just the end of the
                # farg line
                farg_end = len(nextline) - 1

            farg = farg_line[farg_start:farg_end]

            if is_multiline:
                # NOTE: we need to remove the last comma since farg would
                # include that here
                comma = make_ctag_str(COLOR_SYMBOL, ",") + make_addrtag()
                comma_idx = farg.find(comma)
                # DEVIATION 2: the C++ remove() call is malformed; this is
                # what the comment describes (and the -1 guard keeps a
                # missing comma from truncating the argument)
                if comma_idx != -1:
                    farg = farg[:comma_idx]

            # -- begin area that doesn't care about multiline 2 --

            pointer_and_part = make_ctag_str(COLOR_SYMBOL, "&")
            farg_removable_part = farg_ctreeaddr + pointer_and_part
            force_farg_parens = False

            if not force_obj:
                if lc.first_arg.op in (ida_hexrays.cot_add, ida_hexrays.cot_sub):
                    # suppose the case when v5 is of type Obj *
                    # but the farg is "v5 + 5", it would reformat as v5 + 5->func();
                    # in most cases the cast expr would take over and force parentheses
                    # but here, we need to do it manually
                    force_farg_parens = True

                elif lc.first_arg.op == ida_hexrays.cot_obj:
                    obj_type = ida_typeinf.tinfo_t()
                    ida_nalt.get_tinfo(obj_type, lc.first_arg.obj_ea)
                    if obj_type.is_array():
                        array_tdata = ida_typeinf.array_type_data_t()
                        obj_type.get_array_details(array_tdata)
                        force_obj = not array_tdata.elem_type.is_ptr()
                        suffix_expr += (
                            make_ctag_str(COLOR_SYMBOL, "[")
                            + make_ctag_str(COLOR_KEYWORD, "0")
                            + make_ctag_str(COLOR_SYMBOL, "]")
                        )

                elif lc.first_arg.op == ida_hexrays.cot_ref:
                    # the expr part of &expr
                    referenced_farg = lc.first_arg.x
                    # DEVIATION 4: node.index instead of treeitems.index(node)
                    referenced_cart_ctindex = referenced_farg.index

                    if referenced_cart_ctindex != -1:
                        force_obj_cond = (
                            farg_removable_part
                            + make_addr(referenced_cart_ctindex)
                        )

                        # if it actually references the expr, it's not a pointer
                        # force it to be treated as such
                        force_obj = farg.find(force_obj_cond) != -1

                    if referenced_farg.op in (
                        ida_hexrays.cot_memptr,
                        ida_hexrays.cot_memref,
                        ida_hexrays.cot_idx,
                    ):
                        force_obj = True

                    if force_obj:
                        # if we treat it as not a pointer, we need to remove the
                        # & part of &expr so that we use expr.Function(...)
                        # instead of &expr.Function()
                        #
                        # The text to drop is the argument's own address tag
                        # followed by the "&" the reference printed.  The
                        # reference normally opens the argument, so an anchored
                        # match is taken first; only a later occurrence is
                        # searched for.  When the operand's address tag is also
                        # known it is required as well, so that a bare
                        # tag+ampersand repeated earlier in the text cannot be
                        # cut instead; the bare sequence stays as a fallback.
                        if farg.startswith(farg_removable_part):
                            cut = 0
                        else:
                            cut = -1
                            if referenced_cart_ctindex != -1:
                                cut = farg.find(
                                    farg_removable_part
                                    + make_addr(referenced_cart_ctindex)
                                )
                            if cut == -1:
                                cut = farg.find(farg_removable_part)
                        if cut != -1:
                            farg = (farg[:cut]
                                    + farg[cut + len(farg_removable_part):])

            # determine which call operator to use depending on what the call item is
            if (not lc.first_arg.type.is_ptr()) or force_obj:
                call_operator = make_ctag_str(COLOR_SYMBOL, ".")
            else:
                call_operator = make_ctag_str(COLOR_SYMBOL, "->")

            # -- end area that doesn't care about multiline 2 --

            final_farg = prefix_expr[0] + farg + suffix_expr
            if len(prefix_expr[0]) or force_farg_parens:
                final_farg = (
                    make_ctag_str(COLOR_SYMBOL, "(")
                    + final_farg
                    + make_ctag_str(COLOR_SYMBOL, ")")
                )

            if not is_multiline:
                begin_until_func_start = curline[:func_start]
                post_farg_part = curline[post_farg:]

                curline = (
                    begin_until_func_start
                    + final_farg
                    + call_operator
                    + make_addr(lc.func_ctidx)
                    + make_ctag_str(COLOR_DEMNAME, actual_funcname)
                    + make_ctag_str(COLOR_SYMBOL, "(")
                    + ("" if lc.second_arg is not None else arg_sep)
                    + post_farg_part
                )
                sv[lineidx].line = curline
            else:
                # the idea is
                # before:          after:
                # 1. func(         1. [deleted]   1 = curline
                # 2.     farg      2. farg.func(  2 = nextline
                begin_until_func = curline[:func_start]  # indentation []func(

                num = 0
                while num < len(final_farg) and final_farg[num] == "\t":
                    num += 1
                if num:
                    final_farg = final_farg[num:]

                sv[lineidx + 1].line = (
                    begin_until_func
                    + final_farg
                    + call_operator
                    + make_addr(lc.func_ctidx)
                    + make_ctag_str(COLOR_DEMNAME, actual_funcname)
                    + make_ctag_str(COLOR_SYMBOL, "(")
                    + make_addr(lc.func_ctidx)
                )

                # DEVIATION 5: strvec_t has no python-visible erase-by-iterator;
                # shift the tail down and shrink the vector by one
                _erase_line(sv, lineidx)

                # iterating after this is NOT safe, exit
                break

            lineidx += 1

    _split_heavy_function(func, sv)
    _normalize_member_header_pass(func, sv)
    _check_emitted_function(func, sv, before_text)
    return 0

def _split_heavy_function(func, sv):
    """Run the heavy-function splitter, guarding the plugin against failure.

    The split pass rewrites the printed pseudocode text in place and returns
    the number of helpers it created.  Whatever goes wrong inside it (an
    unexpected pseudocode shape, a decompiler object that does not cooperate)
    must not take the reformatter down with it, so every exception is reported
    in the output window and swallowed.
    """
    if func is None or sv is None:
        return 0
    try:
        return cppfmt_split.split_large_function(func, sv)
    except Exception as exc:
        ida_kernwin.msg(
            "[HexRays-CppFormatter] split pass failed: %r\n" % (exc,)
        )
        return 0


def _normalize_member_header_pass(func, sv):
    """Run the constructor/destructor header pass, guarding against failure.

    Same contract as :func:`_split_heavy_function`: the pass rewrites printed
    lines in place, so anything unexpected about the pseudocode shape is
    reported and swallowed rather than taking the reformatting down.
    """
    if func is None or sv is None:
        return False
    try:
        return _normalize_member_header(func, sv)
    except Exception as exc:
        ida_kernwin.msg(
            "[HexRays-CppFormatter] header pass failed: %r\n" % (exc,)
        )
        return False

def _check_emitted_function(func, sv, before_text=None):
    """Check the emitted text with clang, reporting what remains.

    ``sv`` is the printed pseudocode after every reformatting pass.  The lines
    are stripped of colour tags and handed to :mod:`cppfmt_clang`, which
    generates the stub declarations the text needs from the type library and
    then parses the result as one C++ translation unit.  The diagnostics that
    remain, past the stub preamble, are defects in the emitted code and are
    echoed to the output window.

    When ``before_text`` is given the two texts are compared as syntax trees
    as well, so a rewrite that dropped a call or lost a definition is
    reported even if the result happens to still parse.

    Like the split pass this is advisory: any failure inside the clang
    bindings is printed and swallowed, because a reformatting run must not
    depend on the checker being healthy.
    """
    if cppfmt_clang is None or sv is None:
        return
    try:
        # colour tags would only confuse the parser, so strip them first
        text = _plain_pseudocode(sv)
        errors, preamble, stubs = cppfmt_clang.check_function(text)
        lines = preamble.split("\n")
        # ``check_function`` returns every diagnostic past the stub preamble.
        # Severity 3 and up are real errors: the emitted text would not
        # compile.  Lower severities are warnings from the generated stubs
        # (pointer-to-int casts, string literal binding) and are only
        # counted, because printing them would bury the errors.
        hard = [d for d in errors if d.severity >= 3]
        soft = [d for d in errors if d.severity < 3]
        if errors or stubs:
            ida_kernwin.msg(
                "[HexRays-CppFormatter] clang: %d stub%s, %d error%s, "
                "%d warning%s\n"
                % (stubs, "" if stubs == 1 else "s",
                   len(hard), "" if len(hard) == 1 else "s",
                   len(soft), "" if len(soft) == 1 else "s")
            )
        for diag in hard[:5]:
            ida_kernwin.msg(
                "[HexRays-CppFormatter] clang: line %d: %s\n"
                % (diag.line - len(lines), diag.spelling)
            )
        # the rewrite may not lose a call or a function definition
        if before_text is not None:
            lost, gone, new = cppfmt_clang.ast_consistency(before_text, text)
            if lost or gone:
                ida_kernwin.msg(
                    "[HexRays-CppFormatter] clang: rewrite changed the tree: "
                    "lost calls %s, lost functions %s, added functions %d\n"
                    % (sorted(lost)[:5], sorted(gone)[:5], len(new))
                )
    except cppfmt_clang.ClangCheckIncomplete as exc:
        ida_kernwin.msg(
            "[HexRays-CppFormatter] clang check incomplete: %s\n" % (exc,)
        )
    except Exception as exc:
        ida_kernwin.msg(
            "[HexRays-CppFormatter] clang check failed: %r\n" % (exc,)
        )


def _plain_pseudocode(sv):
    """The pseudocode text with IDA's colour tags removed."""
    out = []
    for i in range(sv.size()):
        try:
            out.append(ida_lines.tag_remove(sv[i].line))
        except Exception:
            out.append(str(sv[i].line))
    return "\n".join(out)

def _erase_line(sv, index):
    """Remove one line from a ``strvec_t`` (see DEVIATION 5)."""
    n = sv.size()
    if index < 0 or index >= n:
        return
    for j in range(index, n - 1):
        sv[j].line = sv[j + 1].line
    sv.resize(n - 1)


def _insert_line(sv, index, text):
    """Insert one line at ``index`` in a ``strvec_t``, shifting the tail down."""
    n = sv.size()
    if index < 0 or index > n:
        index = n
    sv.resize(n + 1)
    for j in range(n, index, -1):
        sv[j].line = sv[j - 1].line
    sv[index].line = text


def _demangled_qualified_name(ea):
    """Qualified name of the function at ``ea``, e.g. ``Ns::Base::Base``.

    The long (demangled) name printed by IDA looks like
    ``public: __thiscall CMsoControl::CMsoControl(void)``; the qualified name
    is the last space separated token before the parameter list.  Falls back to
    the raw mangled name when demangling is unavailable.
    """
    longname = ida_name.get_long_name(ea, 0) or ""
    paren = longname.find("(")
    head = longname[:paren] if paren != -1 else longname
    best = ""
    for tok in head.split():
        if "::" in tok:
            best = tok
    if best:
        return best
    mangled = ida_name.get_name(ea) or ""
    at = mangled.find("@@")
    if mangled.startswith("??0") and at > 3:
        return mangled[3:at]
    return ""
# --- constructor / destructor headers (added pass) ---------------------------

#: MSVC mangling prefixes that mark a member as a constructor or a destructor.
#: The constructor prefix also lets the class be read straight from the mangled
#: name, which is what identifies a constructor when the printed header carries
#: no qualification at all.
_CTOR_PREFIX = "??0"
_DTOR_PREFIX = "??1"

#: A constructor or destructor header as Hex-Rays prints it: a return type, a
#: calling convention and the qualified name.  A constructor prints the class
#: twice (``CFoo *__thiscall CFoo::CFoo(``), a destructor once with a tilde.
_CTOR_HEAD_RE = re.compile(
    r"^(?P<pre>.*?\b(?P<cc>__\w+)\s+)"
    r"(?P<qual>[A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)*)\s*\("
)


def _class_from_mangled(ea):
    """The class a mangled constructor/destructor name belongs to, or ``""``."""
    try:
        mangled = ida_name.get_name(ea) or ""
    except Exception:
        return ""
    if not mangled.startswith((_CTOR_PREFIX, _DTOR_PREFIX)):
        return ""
    at = mangled.find("@@")
    if at <= 3:
        return ""
    return mangled[3:at]


def _is_ctor_or_dtor(func):
    """True when ``func`` is a constructor or a destructor."""
    ea = int(getattr(func, "entry_ea", 0) or 0)
    if ea and _class_from_mangled(ea):
        return True
    qual = _demangled_qualified_name(ea) if ea else ""
    parts = [p for p in qual.split("::") if p]
    if len(parts) >= 2 and parts[-1].startswith("~"):
        return True
    return bool(len(parts) >= 2 and parts[-1] == parts[-2])


def _drop_param(text, name):
    """``text`` (a parameter list's contents) without the parameter `name`."""
    parts = [p.strip() for p in cppfmt_split._split_top_level(text)]
    kept = [p for p in parts if p and not re.search(r"\b%s$" % re.escape(name), p)]
    if len(kept) == len(parts):
        return None
    return ", ".join(kept)


def _normalize_member_header(func, sv):
    """Rewrite a constructor or destructor header into standard C++ spelling.

    Hex-Rays prints a member function in C-with-dots style, which for a
    constructor or a destructor is not legal C++ at all::

        CMsoToolbarSet *__thiscall CMsoToolbarSet::CMsoToolbarSet(
                CMsoToolbarSet *this,
                tagMSOINST *a1,
                HWND a4)
        void __thiscall CMsoToolbar::~CMsoToolbar(CMsoToolbar *this)

    Neither may have a return type, and neither takes an object pointer as a
    parameter, so the pass drops both and leaves the calling convention and the
    qualified name, which are what a definition actually consists of.  A
    constructor that ends in ``return this;`` is rewritten to ``return;`` for
    the same reason: a constructor returns nothing.

    Every rewritten line is written plain (no colour tags).  The pass runs
    after the splitter, which needs the original spelling to parse the header,
    and before the clang check, which wants the standard one.
    """
    if func is None or sv is None or not _is_ctor_or_dtor(func):
        return False
    ea = int(getattr(func, "entry_ea", 0) or 0)
    mangled = ida_name.get_name(ea) or "" if ea else ""
    is_dtor = mangled.startswith(_DTOR_PREFIX)
    if not is_dtor:
        qual = _demangled_qualified_name(ea) if ea else ""
        parts = [p for p in qual.split("::") if p]
        is_dtor = bool(parts and parts[-1].startswith("~"))

    n = sv.size()
    # the opening brace of the body
    open_idx = -1
    for i in range(n):
        if ida_lines.tag_remove(sv[i].line).strip() == "{":
            open_idx = i
            break
    if open_idx <= 0:
        return False

    # the prototype block: the contiguous non-blank lines above the brace
    first = open_idx
    while first > 0:
        txt = ida_lines.tag_remove(sv[first - 1].line)
        if not txt.strip() or txt.lstrip().startswith(("//", "#")):
            break
        first -= 1
    proto = [ida_lines.tag_remove(sv[k].line) for k in range(first, open_idx)]
    joined = " ".join(t.strip() for t in proto)
    m = _CTOR_HEAD_RE.match(joined)
    if not m:
        return False
    qual = m.group("qual")
    cc = m.group("cc")
    tail = joined[m.end():]
    close = tail.rfind(")")
    if close == -1:
        return False
    params = tail[:close]
    if is_dtor:
        # a destructor takes no parameters at all
        new_head = "%s %s()" % (cc, qual)
    else:
        rest = _drop_param(params, "this")
        if rest is None:
            rest = params.strip()
        new_head = "%s %s(%s)" % (cc, qual, rest)

    sv[first].line = cppfmt_split._tag_line(new_head)
    for i in sorted(range(first + 1, open_idx), reverse=True):
        _erase_line(sv, i)
    if not is_dtor:
        for i in range(open_idx + 1, sv.size()):
            txt = ida_lines.tag_remove(sv[i].line)
            if txt.strip() == "return this;":
                pad = txt[:len(txt) - len(txt.lstrip())]
                sv[i].line = cppfmt_split._tag_line(pad + "return;")
    return True



def _restore_ctor_initializers(func, sv):
    """Restore C++ constructor initializer lists.

    Hex-Rays prints a base-class constructor call as the first statement of a
    constructor::

        CMsoCtlN2 *__thiscall CMsoCtlN2::CMsoCtlN2(CMsoCtlN2 *this, ...)
        {
          this->CMsoControl(a2, 1634, 0);
          ...

    In standard C++ the base class is initialised in the member initializer
    list instead, so each leading base-constructor call is removed from the
    body and folded into ``: Base(args), ...`` placed just before the opening
    brace.  Returns True when the text was changed.
    """
    mangled = ida_name.get_name(func.entry_ea) or ""
    if not mangled.startswith("??0"):
        return False

    body = func.body
    if body.op != ida_hexrays.cit_block:
        return False
    nstmt = body.cblock.size()

    inits = []
    stmt_tags = []
    k = 0
    while k < nstmt:
        stmt = body.cblock[k]
        if stmt.op != ida_hexrays.cit_expr:
            break
        call = stmt.cexpr
        if call.op != ida_hexrays.cot_call:
            break
        callee = call.x
        if callee.op != ida_hexrays.cot_obj:
            break
        callee_mangled = ida_name.get_name(callee.obj_ea) or ""
        if not callee_mangled.startswith("??0"):
            break  # not a constructor call
        args = call.a
        if args.size() == 0:
            break
        this_arg = args[0]
        if this_arg.op != ida_hexrays.cot_var or this_arg.v.idx != 0:
            break  # not called on this

        base_name = _demangled_qualified_name(callee.obj_ea)
        if not base_name:
            break
        if "::" in base_name:
            base_name = base_name.rsplit("::", 1)[0]

        arg_texts = []
        for j in range(1, args.size()):
            arg_texts.append(
                ida_lines.tag_remove(args[j].cexpr.print1(None)).strip()
            )
        inits.append(base_name + "(" + ", ".join(arg_texts) + ")")
        stmt_tags.append(make_addr(stmt.index))
        k += 1

    if not inits:
        return False

    # the opening brace of the constructor body
    brace_line = -1
    for i in range(sv.size()):
        if ida_lines.tag_remove(sv[i].line).strip() == "{":
            brace_line = i
            break
    if brace_line == -1:
        return False

    # printed lines carrying the statements that are folded into the list
    erase_lines = []
    for tag in stmt_tags:
        for i in range(brace_line + 1, sv.size()):
            if tag in sv[i].line:
                erase_lines.append(i)
    if not erase_lines:
        return False

    init_line = "  : " + ", ".join(inits)

    for i in sorted(set(erase_lines), reverse=True):
        _erase_line(sv, i)
    _insert_line(sv, brace_line, init_line)
    return True


# --- `new` expressions (added pass) -------------------------------------------

#: Unary operators that wrap an operand without changing which object it
#: denotes.  Hex-Rays wraps the result of ``operator new`` in a cast to the
#: class pointer, sometimes with a reference or pointer conversion around it.
_TRANSPARENT_OPS = (ida_hexrays.cot_cast, ida_hexrays.cot_ptr, ida_hexrays.cot_ref)


def _unwrap(expr):
    """Strip transparent wrapper operators, returning the inner expression."""
    while expr is not None and expr.op in _TRANSPARENT_OPS:
        expr = expr.x
    return expr


def _is_operator_new(call):
    """Is ``call`` a call to a global ``operator new``?"""
    if call is None or call.op != ida_hexrays.cot_call:
        return False
    if call.x.op != ida_hexrays.cot_obj:
        return False
    mangled = ida_name.get_name(call.x.obj_ea) or ""
    if mangled.startswith("??2@"):
        return True
    return "operator new(" in (ida_name.get_long_name(call.x.obj_ea, 0) or "")


class _BlockFinder(ida_hexrays.ctree_visitor_t):
    """Collect every ``cit_block`` in the function body.

    The new-expansion pattern is matched against consecutive statements of a
    block, and the switch statement this pass was developed on keeps each case
    in its own block, so visiting all blocks covers both switch arms and plain
    statement lists without special-casing the parent.
    """

    def __init__(self):
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.blocks = []

    def visit_insn(self, i):
        if i.op == ida_hexrays.cit_block:
            self.blocks.append(i)
        return 0


class _LabelFinder(ida_hexrays.ctree_visitor_t):
    """Collect label definitions and the gotos that target each label.

    Hex-Rays has no separate label node: a label is an attribute
    (``label_num``) of the statement it precedes, and ``-1`` means "no label".
    """

    def __init__(self):
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.labels = {}
        self.gotos = {}

    def visit_insn(self, i):
        if i.label_num >= 0:
            self.labels[i.label_num] = i
        if i.op == ida_hexrays.cit_goto:
            self.gotos.setdefault(i.cgoto.label_num, []).append(i)
        return 0


class _TagCollector(ida_hexrays.ctree_visitor_t):
    """Collect the ``index`` of every item in one statement's subtree.

    DEVIATION 13: an item's printed address tag carries ``index``, not its
    position in ``treeitems``, and labelled statements report ``index == -1``
    (their address tag is then absent from the text), so the collector drops
    negative indices instead of building a tag that can never match.
    """

    def __init__(self):
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.tags = set()

    def _add(self, node):
        if node.index >= 0:
            self.tags.add(node.index)

    def visit_insn(self, i):
        self._add(i)
        return 0

    def visit_expr(self, e):
        self._add(e)
        return 0


def _address_tag_map(sv):
    """Map every address tag in the pseudocode to the lines it occurs on."""
    amap = {}
    for i in range(sv.size()):
        line = sv[i].line
        pos = 0
        while True:
            pos = line.find(make_addrtag(), pos)
            if pos == -1:
                break
            amap.setdefault(line[pos:pos + addrtag_len()], set()).add(i)
            pos += addrtag_len()
    return amap


def _statement_lines(sv, amap, stmt):
    """The set of pseudocode lines that print ``stmt``'s subtree."""
    collector = _TagCollector()
    collector.apply_to(stmt, None)
    lines = set()
    for idx in collector.tags:
        lines |= amap.get(make_addr(idx), set())
    return lines


def _match_new_expansion(block, labels):
    """Collect every ``new`` expansion in ``block``.

    The expansion Hex-Rays prints for ``p = new T(args);`` is three
    consecutive statements of the same block::

        p = (T *)operator new(size, ...);      # a
        if ( p == nullptr )                     # b
          goto LABEL_n;
        res = (R *)T::T(p, args...);            # c

    ``res`` is a different variable from the temporary ``p``: the null branch
    assigns the *result* slot, which is why the label's target is checked for
    being an assignment of a null constant rather than for assigning ``p``.

    A block can hold more than one expansion, so every run is reported and the
    cursor advances past the matched run.

    Returns a list of ``(first, second, third, result_var_idx, temporary_idx,
    label, constructor_call)`` tuples; empty when nothing matches.
    """
    var = ida_hexrays
    cb = block.cblock
    n = cb.size()
    found = []
    for k in range(max(0, n - 2)):
        first, second, third = cb[k], cb[k + 1], cb[k + 2]
        if first.op != var.cit_expr or second.op != var.cit_if:
            continue
        if third.op != var.cit_expr:
            continue

        # a: p = (T *)operator new(size, ...)
        a = first.cexpr
        if a.op != var.cot_asg or a.x.op != var.cot_var:
            continue
        temp = a.x.v.idx
        if not _is_operator_new(_unwrap(a.y)):
            continue

        # b: if ( p == nullptr ) goto LABEL_n;
        bif = second.cif
        if bif.ielse is not None or bif.expr.op != var.cot_eq:
            continue
        lhs, rhs = bif.expr.x, bif.expr.y
        if rhs.op == var.cot_var:
            lhs, rhs = rhs, lhs
        if lhs.op != var.cot_var or lhs.v.idx != temp:
            continue
        if rhs.op != var.cot_num or not rhs.is_zero_const():
            continue
        then = bif.ithen
        if then.op == var.cit_block:
            if then.cblock.size() != 1:
                continue
            then = then.cblock[0]
        if then.op != var.cit_goto:
            continue
        label = then.cgoto.label_num
        if label < 0 or label not in labels:
            continue

        # the label's statement must be the null fallback: res = nullptr;
        target = labels[label]
        if target.op != var.cit_expr:
            continue
        tgt = target.cexpr
        if tgt.op != var.cot_asg:
            continue
        if tgt.y.op != var.cot_num or not tgt.y.is_zero_const():
            continue

        # c: res = (R *)T::T(p, args...)
        c = third.cexpr
        if c.op != var.cot_asg or c.x.op != var.cot_var:
            continue
        call = _unwrap(c.y)
        if call is None or call.op != var.cot_call:
            continue
        if call.x.op != var.cot_obj:
            continue
        ctor = ida_name.get_name(call.x.obj_ea) or ""
        if not ctor.startswith("??0"):
            continue
        if call.a.size() < 1 or call.a[0].op != var.cot_var:
            continue
        if call.a[0].v.idx != temp:
            continue

        found.append((first, second, third, c.x.v.idx, temp, label, call))
    return found


def _single_statement(arm):
    """The single statement inside an ``if`` arm, unwrapping a block.

    Only a one-statement block is unwrapped; anything longer is not a
    straight-line arm and is reported as ``None`` so callers refuse to fold.
    """
    if arm is None:
        return None
    if arm.op == ida_hexrays.cit_block:
        if arm.cblock.size() != 1:
            return None
        return arm.cblock[0]
    return arm


def _ctor_assignment(stmt, temp):
    """Match ``res = (R *)T::T(temp, args...)``; return (result_idx, call)."""
    var = ida_hexrays
    if stmt is None or stmt.op != var.cit_expr:
        return None
    c = stmt.cexpr
    if c.op != var.cot_asg or c.x.op != var.cot_var:
        return None
    call = _unwrap(c.y)
    if call is None or call.op != var.cot_call:
        return None
    if call.x.op != var.cot_obj:
        return None
    ctor = ida_name.get_name(call.x.obj_ea) or ""
    if not ctor.startswith("??0"):
        return None
    if call.a.size() < 1 or call.a[0].op != var.cot_var:
        return None
    if call.a[0].v.idx != temp:
        return None
    return c.x.v.idx, call


def _null_assignment(stmt, result_idx):
    """Is ``stmt`` the null fallback ``res = nullptr;`` of ``result_idx``?"""
    var = ida_hexrays
    if stmt is None or stmt.op != var.cit_expr:
        return False
    c = stmt.cexpr
    if c.op != var.cot_asg or c.x.op != var.cot_var:
        return False
    if c.x.v.idx != result_idx:
        return False
    return c.y.op == var.cot_num and c.y.is_zero_const()


def _match_new_if_else(block):
    """Collect every goto-less ``new`` expansion in ``block``.

    Hex-Rays lowers ``res = new T(args);`` a second way when the null
    fallback stays inside an ``else`` arm instead of jumping to a label::

        p = (T *)operator new(size, ...);       # a
        if ( p != nullptr )                     # b
          res = (R *)T::T(p, args...);          # c
        else
          res = nullptr;

    The arms may be bare statements or one-statement blocks, and the mirrored
    spelling (``if ( p == nullptr )`` with the null assignment on the then
    side) is accepted too.  The non-null arm must be exactly the constructor
    assignment: a block that does more than construct there -- the usual
    ``new`` followed by an initialisation helper -- is left untouched.

    Returns a list of ``(first, second, ctor_stmt, null_stmt, result_var_idx,
    temporary_idx, constructor_call)`` tuples; empty when nothing matches.
    """
    var = ida_hexrays
    cb = block.cblock
    n = cb.size()
    found = []
    for k in range(max(0, n - 1)):
        first, second = cb[k], cb[k + 1]
        if first.op != var.cit_expr or second.op != var.cit_if:
            continue

        # a: p = (T *)operator new(size, ...)
        a = first.cexpr
        if a.op != var.cot_asg or a.x.op != var.cot_var:
            continue
        temp = a.x.v.idx
        if not _is_operator_new(_unwrap(a.y)):
            continue

        # b: if ( p != nullptr ) ... else ...
        bif = second.cif
        if bif.ielse is None:
            continue
        cond = bif.expr
        if cond.op not in (var.cot_eq, var.cot_ne):
            continue
        lhs, rhs = cond.x, cond.y
        if rhs.op == var.cot_var:
            lhs, rhs = rhs, lhs
        if lhs.op != var.cot_var or lhs.v.idx != temp:
            continue
        if rhs.op != var.cot_num or not rhs.is_zero_const():
            continue

        then_stmt = _single_statement(bif.ithen)
        else_stmt = _single_statement(bif.ielse)
        if then_stmt is None or else_stmt is None:
            continue
        if cond.op == var.cot_ne:
            ctor_stmt, null_stmt = then_stmt, else_stmt
        else:
            ctor_stmt, null_stmt = else_stmt, then_stmt

        # c: res = (R *)T::T(p, args...)
        ctor = _ctor_assignment(ctor_stmt, temp)
        if ctor is None:
            continue
        result_idx, call = ctor
        if not _null_assignment(null_stmt, result_idx):
            continue

        found.append((first, second, ctor_stmt, null_stmt, result_idx, temp,
                      call))
    return found

def _new_arguments(call):
    """Render the constructor arguments after the object pointer.

    The placement and size arguments of ``operator new`` are not part of the
    C++ expression, so only the constructor's own arguments are kept, starting
    after the ``this`` pointer at ``call.a[0]``.
    """
    parts = []
    for j in range(1, call.a.size()):
        arg = call.a[j].cexpr
        parts.append(ida_lines.tag_remove(arg.print1(None)).strip())
    return ", ".join(parts)


def _drop_dead_label(sv, label):
    """Remove the ``LABEL_n:`` line no remaining goto refers to."""
    wanted = "LABEL_%d:" % label
    for i in range(sv.size() - 1, -1, -1):
        if ida_lines.tag_remove(sv[i].line).strip() == wanted:
            _erase_line(sv, i)
            return True
    return False


def _drop_unused_declaration(sv, name):
    """Remove a local declaration whose variable is no longer mentioned.

    Only a bare declaration line (no call and no assignment, trailing ``//``
    comment ignored) is removed, and only when ``name`` occurs exactly once in
    the whole pseudocode: the declaration itself.
    """
    pattern = re.compile(r"\b%s\b" % re.escape(name))
    hits = [i for i in range(sv.size())
            if pattern.search(ida_lines.tag_remove(sv[i].line))]
    if len(hits) != 1:
        return False
    text = ida_lines.tag_remove(sv[hits[0]].line).split("//", 1)[0].strip()
    if not text.endswith(";") or "(" in text or "=" in text:
        return False
    _erase_line(sv, hits[0])
    return True


def _restore_new_expressions(func, sv):
    """Collapse ``operator new`` expansions into ``new T(args)`` expressions.

    Hex-Rays has already lowered ``p = new T(args);`` into the allocation, a
    null test, and the constructor call.  Each matching three-statement run is
    replaced by one ``res = new T(args);`` line, and the leftovers of the
    lowering are removed: the label line when no goto still refers to it, and
    the temporary pointer's declaration when nothing mentions it any more.

    Returns True when the text was changed.
    """
    blocks = _BlockFinder()
    blocks.apply_to(func.body, None)
    if not blocks.blocks:
        return False

    labels = _LabelFinder()
    labels.apply_to(func.body, None)

    amap = _address_tag_map(sv)
    plan = []
    consumed = {}
    for block in blocks.blocks:
        matches = []
        for match in _match_new_expansion(block, labels.labels):
            (first, second, third, result_idx, temp_idx, label,
             call) = match
            matches.append(((first, second, third), result_idx, temp_idx,
                            label, call))
        for match in _match_new_if_else(block):
            (first, second, ctor_stmt, null_stmt, result_idx, temp_idx,
             call) = match
            matches.append(((first, second, ctor_stmt, null_stmt),
                            result_idx, temp_idx, None, call))
        for stmts, result_idx, temp_idx, label, call in matches:
            lines = set()
            for stmt in stmts:
                lines |= _statement_lines(sv, amap, stmt)
            if not lines:
                continue
            lo, hi = min(lines), max(lines)
            # DEVIATION 13: the matched statements must print as one
            # contiguous run of lines that starts on the first statement's
            # own address tag, and the replacement covers all of them, so a
            # multi-line expansion is collapsed as a unit.
            if len(lines) != hi - lo + 1:
                continue
            if make_addr(stmts[0].index) not in sv[lo].line:
                continue
            plan.append((lo, hi, lines, result_idx, temp_idx, label, call))
            if label is not None:
                consumed[label] = consumed.get(label, 0) + 1

    if not plan:
        return False

    result_names = []
    temp_names = []
    # apply bottom-up so the earlier line numbers stay valid
    for lo, hi, lines, result_idx, temp_idx, label, call in sorted(
            plan, key=lambda item: -item[0]):
        class_name = _demangled_qualified_name(call.x.obj_ea)
        class_name = class_name.rsplit("::", 1)[-1]
        if not class_name:
            continue
        indent = ""
        head = ida_lines.tag_remove(sv[lo].line)
        stripped = head.lstrip()
        if stripped:
            indent = head[:len(head) - len(stripped)]
        text = "%s%s = new %s(%s);" % (
            indent,
            func.lvars[result_idx].name,
            class_name,
            _new_arguments(call),
        )
        for i in sorted(lines, reverse=True):
            _erase_line(sv, i)
        _insert_line(sv, lo, text)
        result_names.append(func.lvars[result_idx].name)
        temp_names.append(func.lvars[temp_idx].name)

    for label, insns in labels.gotos.items():
        if len(insns) > consumed.get(label, 0):
            continue
        # no goto still reaches this label: the null branch was folded away
        _drop_dead_label(sv, label)

    for name in temp_names:
        if name and name not in result_names:
            _drop_unused_declaration(sv, name)

    return True

def _expr_text(expr):
    """Tag-free, whitespace-normalised rendering of a ctree expression.

    ``dstr`` is used rather than ``print1`` because it restores the whole
    demangled symbol name: ``print1`` prints a virtual callee as the raw
    mangled ``?InitPx@MsoPref@@UAEHH@Z``, which must never be written into the
    pseudocode text.
    """
    text = ida_lines.tag_remove(expr.dstr())
    return re.sub(r"\s+", " ", text).strip()

def _is_operator_delete(call):
    """Is ``call`` a call to the global ``operator delete``?"""
    if call is None or call.op != ida_hexrays.cot_call:
        return False
    if call.x.op != ida_hexrays.cot_obj:
        return False
    mangled = ida_name.get_name(call.x.obj_ea) or ""
    if mangled.startswith("??3@"):
        return True
    return "operator delete(" in (ida_name.get_long_name(call.x.obj_ea, 0) or "")


def _is_destructor_call(call):
    """Is ``call`` a direct call of a destructor?"""
    if call is None or call.op != ida_hexrays.cot_call:
        return False
    if call.x.op != ida_hexrays.cot_obj:
        return False
    mangled = ida_name.get_name(call.x.obj_ea) or ""
    if mangled.startswith("??1"):
        return True
    return "::~" in (ida_name.get_long_name(call.x.obj_ea, 0) or "")
def _null_tested_expr(cond):
    """The pointer expression a null test examines, or None if not a test."""
    if cond is None:
        return None
    if cond.op == ida_hexrays.cot_ne:
        if cond.y is not None and cond.y.is_zero_const():
            return cond.x
        if cond.x is not None and cond.x.is_zero_const():
            return cond.y
        return None
    if cond.op == ida_hexrays.cot_var:
        return _unwrap(cond)
    return None


def _is_null_test(cond):
    """True when ``cond`` only tests that a pointer expression is non-null."""
    if _null_tested_expr(cond) is None:
        return False
    if cond.op == ida_hexrays.cot_var:
        inner = _unwrap(cond)
        tif = inner.type
        return tif is not None and tif.is_ptr()
    return True


def _mentions(expr, text):
    """Does the printed form of ``expr`` mention the identifier ``text``?"""
    if not text:
        return False
    return re.search(r"\b%s\b" % re.escape(text), _expr_text(expr)) is not None


def _null_guard(cond):
    """Classify an ``if`` guard as a null test.

    Returns ``(kind, other)`` where ``kind`` is ``"null"`` for a bare null
    test, ``"and"`` when the null test is one conjunct of ``&&`` (``other`` is
    then the remaining condition that can replace the guard), ``"and_keep"``
    when the other conjunct still needs the pointer (as in
    ``v8 != nullptr && !InitPx(v8)``, where dropping the null test would let
    ``InitPx`` run on a null pointer), and ``None`` when the guard carries a
    different test.
    """
    if _is_null_test(cond):
        return ("null", None)
    if cond is not None and cond.op == ida_hexrays.cot_land:
        for test, other in ((cond.y, cond.x), (cond.x, cond.y)):
            if not _is_null_test(test):
                continue
            tested = _null_tested_expr(test)
            name = ""
            if tested is not None and tested.op == ida_hexrays.cot_var:
                name = tested.v.getv().name
            if _mentions(other, name):
                # the other conjunct still needs the pointer: the null test
                # must survive, but the body may still be folded
                return ("and_keep", other)
            return ("and", other)
    return (None, None)


def _incoming_assignment(block, index, var):
    """The right-hand side of the assignment to ``var`` just before index."""
    if index < 1:
        return None
    prev = block[index - 1]
    if prev.op != ida_hexrays.cit_expr:
        return None
    asg = prev.cexpr
    if asg.op != ida_hexrays.cot_asg:
        return None
    lhs = _unwrap(asg.x)
    if lhs is None or lhs.op != ida_hexrays.cot_var:
        return None
    if lhs.v.idx != var.v.idx:
        return None
    return asg.y


def _label_name(text):
    """The label a bare ``LABEL_n:`` line defines, or None."""
    m = re.match(r"^\s*(LABEL_\w+):\s*$", text)
    return m.group(1) if m is not None else None


def _targeted_labels(sv, erased):
    """Label names a ``goto`` outside ``erased`` still refers to.

    ``erased`` is a set of line indices about to be removed.  A label line
    carries no address tag, so it belongs to no statement's line set and an
    erase range can swallow it; this reports which of them are still live so
    the caller can refuse the fold instead of leaving a dangling ``goto``.
    """
    referenced = set()
    for i in range(sv.size()):
        if i in erased:
            continue
        referenced.update(
            re.findall(r"\bgoto\s+(LABEL_\w+)\s*;",
                       ida_lines.tag_remove(sv[i].line)))
    return referenced


def _restore_delete_expressions(func, sv):
    """Collapse ``delete`` expansions into ``delete p;`` statements.

    Hex-Rays prints ``delete p;`` as a null-test guard around the destructor
    call and the deallocation::

        if ( p != nullptr )
        {
          T::~T(p);
          operator delete(p);
        }

    The pair is folded into ``delete p;``.  The guard disappears when it is
    nothing but the null test and the guard body is exactly the pair; a
    compound guard (``v2 == 0 && this != nullptr``) keeps its other operand,
    and a guard body with further statements keeps its braces and only loses
    the two call lines (see DEVIATION 15).

    Returns True when the text was changed.
    """
    blocks = _BlockFinder()
    blocks.apply_to(func.body, None)
    if not blocks.blocks:
        return False

    amap = _address_tag_map(sv)
    plan = []
    for block in blocks.blocks:
        cb = block.cblock
        for k in range(cb.size()):
            stmt = cb[k]
            if stmt.op != ida_hexrays.cit_if or stmt.cif.ielse is not None:
                continue
            then = stmt.cif.ithen
            if then is None or then.op != ida_hexrays.cit_block:
                continue
            inner = then.cblock
            if inner.size() < 2:
                continue
            first, second = inner[0], inner[1]
            if first.op != ida_hexrays.cit_expr:
                continue
            if second.op != ida_hexrays.cit_expr:
                continue
            dtor_call, del_call = first.cexpr, second.cexpr
            if not _is_destructor_call(dtor_call):
                continue
            if not _is_operator_delete(del_call):
                continue
            if dtor_call.a.size() != 1 or del_call.a.size() != 1:
                continue
            dtor_arg = _unwrap(dtor_call.a[0].cexpr)
            del_arg = _unwrap(del_call.a[0].cexpr)
            if dtor_arg is None or del_arg is None:
                continue
            dtor_text = _expr_text(dtor_arg)
            del_text = _expr_text(del_arg)
            if not dtor_text or not del_text:
                continue
            if dtor_text != del_text:
                # the destructor is called on the object while operator
                # delete receives the pointer variable loaded from it
                if del_arg.op != ida_hexrays.cot_var:
                    continue
                rhs = _incoming_assignment(cb, k, del_arg)
                if rhs is None or _expr_text(_unwrap(rhs)) != dtor_text:
                    continue
            kind, other = _null_guard(stmt.cif.expr)
            if kind is None:
                continue

            outer = _statement_lines(sv, amap, stmt)
            if not outer:
                continue
            lo, hi = min(outer), max(outer)
            # the statement must print as one contiguous run of lines that
            # starts on its own address tag
            if len(outer) != hi - lo + 1:
                continue
            if make_addr(stmt.index) not in sv[lo].line:
                continue
            dtor_lines = _statement_lines(sv, amap, first)
            del_lines = _statement_lines(sv, amap, second)
            if not dtor_lines or not del_lines:
                continue
            # a label line carries no address tag, so it is not part of either
            # call's line set and the erase range would swallow it.  When a
            # surviving ``goto`` targets such a label the two calls are not a
            # single indivisible unit (the goto may jump between them), so the
            # fold is refused rather than leaving a dangling label reference.
            if inner.size() == 2 and kind == "null":
                erased = set(range(lo, hi + 1))
            else:
                erased = set(dtor_lines) | set(del_lines)
            targeted = _targeted_labels(sv, erased)
            if any(_label_name(ida_lines.tag_remove(sv[i].line)) in targeted
                   for i in erased):
                continue
            plan.append((lo, hi, inner.size(), kind, other, del_text,
                         dtor_lines, del_lines))

    if not plan:
        return False

    # apply bottom-up so the earlier line numbers stay valid
    for (lo, hi, nstmt, kind, other, del_text,
         dtor_lines, del_lines) in sorted(plan, key=lambda item: -item[0]):
        if nstmt == 2 and kind == "null":
            head = ida_lines.tag_remove(sv[lo].line)
            stripped = head.lstrip()
            indent = head[:len(head) - len(stripped)] if stripped else ""
            text = "%sdelete %s;" % (indent, del_text)
            for i in range(hi, lo - 1, -1):
                _erase_line(sv, i)
            _insert_line(sv, lo, text)
            continue

        call_lines = sorted(dtor_lines | del_lines, reverse=True)
        head = ida_lines.tag_remove(sv[min(dtor_lines)].line)
        stripped = head.lstrip()
        indent = head[:len(head) - len(stripped)] if stripped else ""
        for i in call_lines:
            _erase_line(sv, i)
        at = min(call_lines)
        _insert_line(sv, at, "%sdelete %s;" % (indent, del_text))
        if kind == "and" and other is not None:
            head = ida_lines.tag_remove(sv[lo].line)
            stripped = head.lstrip()
            indent = head[:len(head) - len(stripped)] if stripped else ""
            sv[lo].line = "%sif ( %s )" % (indent, _expr_text(other))

    return True

# --- plugin plumbing (C++ lines 615-691) ------------------------------------

def cb_handler(event, *args):
    """Hex-Rays event hook; only ``hxe_func_printed`` is handled."""
    if event == ida_hexrays.hxe_func_printed:
        func = args[0] if args else None
        if func is not None:
            return callback(func)
    return 0


class plugin_ctx_t(ida_idaapi.plugmod_t):
    """Per-database plugin instance."""

    def __init__(self):
        ida_idaapi.plugmod_t.__init__(self)
        self.registered_cb = False
        self.hexrays_inited = False

    def __del__(self):
        try:
            self.uninstall_cb()
            if self.hexrays_inited:
                ida_hexrays.term_hexrays_plugin()
        except Exception:
            pass

    # DEVIATION 12: lazy Hex-Rays initialisation (plugin entry timing).
    def init_hexrays(self):
        """Initialise the decompiler once; True when it is available."""
        if not self.hexrays_inited and ida_hexrays.init_hexrays_plugin():
            self.hexrays_inited = True
        return self.hexrays_inited

    def install_cb(self):
        if not self.registered_cb:
            if ida_hexrays.install_hexrays_callback(cb_handler):
                self.registered_cb = True

    def uninstall_cb(self):
        if self.registered_cb:
            ida_hexrays.remove_hexrays_callback(cb_handler)
            self.registered_cb = False

    def run(self, arg=0):
        global first_run
        # DEVIATION 12: retry the decompiler init deferred from init()
        if not self.init_hexrays():
            return False
        if first_run:
            first_run = False
            self.install_cb()
            return True

        had_enabled = self.registered_cb
        if self.registered_cb:
            self.uninstall_cb()
        else:
            self.install_cb()

        # DEVIATION 11: info() -> ida_kernwin.msg()
        ida_kernwin.msg(
            "C++ Reformatter is now %s." % ("disabled" if had_enabled else "enabled")
        )
        return True


first_run = True

_COM = "C++ function call reformatter"


class cppfmt_plugin_t(ida_idaapi.plugin_t):
    flags = ida_idaapi.PLUGIN_MULTI | ida_idaapi.PLUGIN_PROC
    comment = _COM
    help = _COM
    wanted_name = _COM
    wanted_hotkey = ""

    def init(self):
        # DEVIATION 12: always return a context.  IDA's startup plugin scan
        # runs this before the decompiler can be initialised; returning None
        # here leaves IDA without a plugin object and breaks every later
        # invocation (plugin_t.run: no callable method called 'run').
        plug = plugin_ctx_t()
        self._plug = plug
        if plug.init_hexrays():
            plug.run(0)
        return plug

    def run(self, arg=0):
        # DEVIATION 12: IDA may dispatch the menu command to the plugin_t
        # object; forward to the same context the plugmod uses.
        plug = getattr(self, "_plug", None)
        if plug is None:
            plug = self._plug = plugin_ctx_t()
        return plug.run(arg)


def PLUGIN_ENTRY():
    return cppfmt_plugin_t()
