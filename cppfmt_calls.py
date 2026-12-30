"""C++ spelling restoration passes for ``hexrays_cpp_reformatter.py``.
Three passes live here, all operating on the already-printed pseudocode text
Two passes live here, both operating on the already-printed pseudocode text
only (``cfunc_t.get_pseudocode()`` / ``sv[i].line``); no ctree node is
mutated and nothing is re-printed by Hex-Rays:

``normalize_method_calls``
    Hex-Rays prints a virtual call through the vtable pointer, with the object
    as an explicit first argument::

        v9 = this->lpVtbl->def.PpvClientGet(this);
        LOBYTE(v8) = v4->lpVtbl->FEnabled(v4, (IMsoControl *)this, (void **)v9);

    The pass collapses the vtable hops back to a member call and moves the
    printed ``this`` argument into the receiver position::

        v9 = this->PpvClientGet();
        LOBYTE(v8) = v4->FEnabled(static_cast<IMsoControl *>(this), ...);

``normalize_casts``
    Restores the C++ named cast keywords for the casts Hex-Rays prints in C
    style: ``static_cast<>`` for a class-related pointer conversion
    (inheritance), ``reinterpret_cast<>`` for an unrelated pointer or a
    pointer built from an integer.  A cast to a non-pointer type (e.g. the
    ``(char)v9`` narrowing) is left alone.
``normalize_named_args``
    Hex-Rays writes an argument name and a colon in front of an argument it
    cannot print as a plain value: the implicit ``this`` of a member call, or
    a parameter the decompiler keeps for readability.  The annotation is carried
    by pseudo address tags and is not valid C++, so the pass drops it and leaves
    the plain argument list::

        Project::GetProjKeyValue(this: Proj::lppActiveProj, a2: 42);
        Project::GetProjKeyValue(Proj::lppActiveProj, 42);

The module owns its own copies of the three tag helpers it needs so that it
can be imported by the plugin module without a circular import; they mirror
``make_ctag``/``make_ctag_str``/``make_addr`` in ``hexrays_cpp_reformatter.py``.
"""

import re
import ida_hexrays
import ida_lines
import ida_kernwin
import ida_typeinf

COLOR_ON = ida_lines.COLOR_ON
COLOR_OFF = ida_lines.COLOR_OFF
COLOR_SYMBOL = ida_lines.COLOR_SYMBOL
COLOR_KEYWORD = ida_lines.COLOR_KEYWORD
COLOR_ADDR = ida_lines.COLOR_ADDR

#: ``funcarg_t::flags`` bit marking the implicit ``this`` parameter.
FAI_HIDDEN = ida_typeinf.FAI_HIDDEN


# --- colour tag helpers ------------------------------------------------------

def _tag_char(c):
    """A tag byte, given either as the one-char string or its code."""
    return c if isinstance(c, str) else chr(c)


def make_ctag(c0, c1):
    """Two-char colour tag: a control char plus the colour code."""
    return _tag_char(c0) + _tag_char(c1)


def make_ctag_str(color, s):
    """Wrap ``s`` in a colour start tag and a matching end tag."""
    return make_ctag(COLOR_ON, color) + s + make_ctag(COLOR_OFF, color)


def make_addr(index):
    """Full address tag for a ctree item index: ``\\x01(`` + 16 hex digits."""
    return make_ctag(COLOR_ON, COLOR_ADDR) + "%016X" % (
        index & 0xFFFFFFFFFFFFFFFF if index >= 0 else 0)


# --- type helpers ------------------------------------------------------------

_VT_CACHE = {}


def _tprint(t):
    """Render a tinfo_t, or None on failure."""
    if t is None:
        return None
    try:
        return t._print()
    except Exception:
        return None


def _same_type(a, b):
    """Type identity by printed spelling.

    ``tinfo_t::equals_to`` compares within one type library, which is not the
    case for a type taken from a member and one taken from a node, so the
    printed spelling is used instead.  This is text comparison only; it never
    converts either side.
    """
    pa = _tprint(a)
    return pa is not None and pa == _tprint(b)


def _ptr_pointee(t):
    """The pointed-to type of a pointer type, or None."""
    if t is None or not t.is_ptr():
        return None
    pd = ida_typeinf.ptr_type_data_t()
    return ida_typeinf.tinfo_t(pd.obj_type) if t.get_ptr_details(pd) else None


def _members(t):
    """Members of a udt as a list of ``(name, byteoff, sizebytes, tinfo)``.

    ``udt_type_data_t`` reports member offsets and sizes in bits, so both are
    divided by 8 here.  The returned tinfo_t objects must be copies: a member's
    tinfo_t is a view into the udt_type_data_t container and stops being usable
    once the container is collected.
    """
    if t is None or not t.is_udt():
        return None
    ud = ida_typeinf.udt_type_data_t()
    if not t.get_udt_details(ud):
        return None
    return [(ud[k].name, ud[k].offset // 8, ud[k].size // 8,
             ida_typeinf.tinfo_t(ud[k].type)) for k in range(ud.size())]


def _is_vtable_udt(t, depth=0):
    """True when a udt looks like a vtable block.

    IDA types an interface's vtable as a struct whose members are function
    pointers (possibly nested in further such blocks).  A struct with any other
    kind of member is an object, not a vtable block.
    """
    key = _tprint(t)
    if key in _VT_CACHE:
        return _VT_CACHE[key]
    if t is None or depth > 8 or not t.is_udt():
        return False
    res = True
    mems = _members(t)
    if not mems:
        res = False
    else:
        for _n, _o, _s, mt in mems:
            if mt.is_funcptr():
                continue
            if mt.is_udt() and _is_vtable_udt(mt, depth + 1):
                continue
            res = False
            break
    _VT_CACHE[key] = res
    return res


def _vtable_of(u):
    """The vtable block type reachable from an object type's first members."""
    if u is None or not u.is_udt():
        return None
    for _n, _o, _s, mt in _members(u) or []:
        q = _ptr_pointee(mt)
        if q is not None and _is_vtable_udt(q):
            return q
        if mt.is_udt() and _is_vtable_udt(mt):
            return mt
    return None


def _vtable_contains(vt, tgt, depth=0):
    """True when ``tgt`` is ``vt`` or is nested inside it."""
    if vt is None or tgt is None or depth > 10:
        return False
    if _same_type(vt, tgt):
        return True
    for _n, _o, _s, mt in _members(vt) or []:
        if mt.is_udt() and _vtable_contains(mt, tgt, depth + 1):
            return True
    return False


def _related_by_vtable(a, b):
    """True when two object types share a vtable class.

    Two classes are taken to be in an inheritance relation when one's vtable
    block contains the other's, which is the only class relationship the
    database records for these types.
    """
    va, vb = _vtable_of(a), _vtable_of(b)
    if va is None or vb is None:
        return False
    return _vtable_contains(va, vb) or _vtable_contains(vb, va)


def _udt_of(t):
    """The udt a type is, or points to."""
    if t is None:
        return None
    if t.is_udt():
        return t
    q = _ptr_pointee(t)
    return q if (q is not None and q.is_udt()) else None


def _find_vtable_member(t, byteoff, depth=0):
    """Locate the member at ``byteoff`` in a vtable block.

    Returns ``(name, member_type, parent_type)`` where ``member_type`` and
    ``parent_type`` are tinfo_t copies.
    """
    q = _ptr_pointee(t)
    if q is not None:
        t = q
    if t is None or not t.is_udt() or depth > 8:
        return None
    for name, off, size, mt in _members(t) or []:
        if off == byteoff:
            return name, mt, ida_typeinf.tinfo_t(t)
        if size and off < byteoff < off + size and mt.is_udt():
            r = _find_vtable_member(mt, byteoff - off, depth + 1)
            if r:
                return r
    return None


def _func_args(ftype):
    """The ``func_type_data_t`` of a function or function-pointer type."""
    ft = ftype
    if ft is not None and ft.is_funcptr():
        ft = _ptr_pointee(ft)
    if ft is None or not ft.is_func():
        return None
    fd = ida_typeinf.func_type_data_t()
    return fd if ft.get_func_details(fd) else None


def _is_vtable_holder(node):
    """True when the node names a vtable pointer/block, not an object."""
    t = node.type if node is not None else None
    if t is None:
        return False
    if _is_vtable_udt(t):
        return True
    q = _ptr_pointee(t)
    return q is not None and _is_vtable_udt(q)


def _same_operand(a, b):
    """True when two ctree expressions print the same operand text."""
    if a is None or b is None:
        return False
    ta = ida_lines.tag_remove(a.cexpr.print1(None)).strip()
    tb = ida_lines.tag_remove(b.cexpr.print1(None)).strip()
    return bool(ta) and ta == tb


def _arg_is_object(arg, parent_vt):
    """True when ``arg`` is an object whose vtable is ``parent_vt``'s class."""
    u = _udt_of(arg.type if arg is not None else None)
    if u is None:
        return False
    vt = _vtable_of(u)
    if vt is None:
        return False
    return (_vtable_contains(vt, parent_vt)
            or _vtable_contains(parent_vt, vt))


def _line_of(sv, index):
    """The pseudocode line holding the item with this ctree index.

    The address tag of an item is unique within the line it is printed on, so
    it is a better anchor than the item's text, which can occur several times
    in one line (three ``(struct IStream *)a2`` casts share their spelling).
    """
    tag = make_addr(index)
    for i in range(sv.size()):
        if tag in sv[i].line:
            return i
    return -1


# --- method call normalisation -----------------------------------------------

class _MethodCallFinder(ida_hexrays.ctree_visitor_t):
    """Collect every call whose callee is a member reference/dereference."""

    def __init__(self):
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.calls = []

    def visit_expr(self, e):
        if e.op == ida_hexrays.cot_call and e.x.op in (
                ida_hexrays.cot_memref, ida_hexrays.cot_memptr):
            self.calls.append(e)
        return 0


def _is_plumbing(node):
    """True when this node merely selects a vtable pointer or block."""
    if node.op not in (ida_hexrays.cot_memref, ida_hexrays.cot_memptr):
        return False
    t = node.type
    if t is None:
        return False
    if t.is_udt():
        return _is_vtable_udt(t)
    q = _ptr_pointee(t)
    return q is not None and _is_vtable_udt(q)


def _receiver_node(member_node):
    """Walk out of the vtable plumbing to the object the call is made on.

    Starting from the callee's left operand, each step whose type is a vtable
    block or a pointer to one is a vtable hop; the walk stops at the first
    node that is not, which is the object (``this``, a local, a member...).
    """
    node = member_node
    best = None
    while node is not None and node.op in (
            ida_hexrays.cot_memref, ida_hexrays.cot_memptr) and _is_plumbing(node):
        best = node
        node = node.x
    return node if node is not None else best


def _name_piece(node_index, member_name):
    """The tagged member name for the rewritten callee.

    The name is rebuilt from the member's own name rather than sliced out of
    the callee text, because the callee text also carries the operator of the
    hop that was just removed.
    """
    return make_addr(node_index) + make_ctag_str(COLOR_SYMBOL, member_name)


def _rebuild_call(call, new_callee, first_arg):
    """Print a call expression with a new callee, dropping `first_arg` args."""
    args = [call.a[k].cexpr.print1(None)
            for k in range(first_arg, call.a.size())]
    sep = make_ctag_str(COLOR_SYMBOL, ",") + " "
    return (new_callee + make_addr(call.index)
            + make_ctag_str(COLOR_SYMBOL, "(") + sep.join(args)
            + make_ctag_str(COLOR_SYMBOL, ")"))


def normalize_method_calls(func, sv):
    """Rewrite virtual calls through the vtable in C++ member-call spelling.

    Returns the number of calls changed.  The pass is idempotent: a call whose
    text is no longer present on its line is left alone.
    """
    finder = _MethodCallFinder()
    finder.apply_to(func.body, None)
    changed = 0
    for call in finder.calls:
        node = call.x
        r = _find_vtable_member(node.x.type, node.m)
        if not r:
            continue
        name, mtype, parent = r
        if not _is_vtable_udt(parent):
            continue
        fd = _func_args(mtype)
        if fd is None or fd.size() == 0:
            continue
        # the hidden `this` parameter is printed as the first argument; when
        # that argument is the object the dispatch runs on, move it into the
        # receiver position instead of repeating it in the argument list
        first = 0
        recv = _receiver_node(node.x)
        if (recv is not None and call.a.size() == fd.size()
                and (fd[0].flags & FAI_HIDDEN)
                and _arg_is_object(call.a[0], parent)
                and (_same_operand(call.a[0], recv)
                     or _is_vtable_holder(recv))):
            first = 1
            recv = call.a[0]
            # the implicit `this` is printed with an upcast to the declaring
            # class; in C++ spelling the receiver already has the right type,
            # so that cast is dropped rather than kept in front of it
            if recv.op == ida_hexrays.cot_cast and recv.x is not None:
                inner = recv.x
                if _related_by_vtable(_udt_of(inner.type), _udt_of(recv.type)):
                    recv = inner
        if recv is None:
            continue
        call_text = call.cexpr.print1(None)
        recv_text = recv.cexpr.print1(None)
        op = "->" if recv.type.is_ptr() else "."
        new_callee = (recv_text + make_ctag_str(COLOR_SYMBOL, op)
                      + _name_piece(node.index, name))
        new_text = _rebuild_call(call, new_callee, first)
        idx = _line_of(sv, call.index)
        if idx < 0 or call_text not in sv[idx].line:
            continue
        sv[idx].line = sv[idx].line.replace(call_text, new_text, 1)
        changed += 1
    return changed


# --- cast keyword restoration -------------------------------------------------

class _CastFinder(ida_hexrays.ctree_visitor_t):
    """Collect every cast expression."""

    def __init__(self):
        ida_hexrays.ctree_visitor_t.__init__(self, ida_hexrays.CV_FAST)
        self.casts = []

    def visit_expr(self, e):
        if e.op == ida_hexrays.cot_cast:
            self.casts.append(e)
        return 0


def split_cast_text(text, index):
    """Split a cast's ``print1`` output into ``(type_text, operand_text)``.

    Hex-Rays prints a cast as its address tag, the parenthesised type and then
    the operand; the type keeps its colour tags and the parens are symbol
    tags.  Returns None when the text does not have that shape.
    """
    tag = make_addr(index)
    if not text.startswith(tag):
        return None
    rest = text[len(tag):]
    open_tag = make_ctag_str(COLOR_SYMBOL, "(")
    close_tag = make_ctag_str(COLOR_SYMBOL, ")")
    if not rest.startswith(open_tag):
        return None
    rest = rest[len(open_tag):]
    pos = rest.find(close_tag)
    if pos < 0:
        return None
    return rest[:pos], rest[pos + len(close_tag):]


def _cast_kind(cast):
    """Which named C++ cast this conversion should be written as, if any.

    Only pointer targets are rewritten.  A conversion between two classes whose
    vtables place them in one inheritance relation is ``static_cast``; any other
    pointer conversion, and a pointer built from an integer, is
    ``reinterpret_cast``.  A narrowing to a non-pointer type (``(char)v9``) is
    not touched.
    """
    tgt = cast.type
    src = cast.x.type
    if tgt is None or src is None or not tgt.is_ptr():
        return None
    t_udt = _udt_of(tgt)
    s_udt = _udt_of(src)
    if t_udt is not None and s_udt is not None:
        if _same_type(t_udt, s_udt):
            return None
        if _related_by_vtable(s_udt, t_udt):
            return "static_cast"
    if src.is_ptr() or src.is_integral():
        return "reinterpret_cast"
    return None


def normalize_casts(func, sv):
    """Rewrite C-style casts as ``static_cast<>`` / ``reinterpret_cast<>``.

    Returns the number of casts changed.  Idempotent in the same way as
    :func:`normalize_method_calls`.
    """
    finder = _CastFinder()
    finder.apply_to(func.body, None)
    changed = 0
    for cast in finder.casts:
        kw = _cast_kind(cast)
        if kw is None:
            continue
        text = cast.cexpr.print1(None)
        parts = split_cast_text(text, cast.index)
        if parts is None:
            continue
        type_tag, operand = parts
        if not operand or not text.endswith(operand):
            continue
        new_text = (make_ctag_str(COLOR_KEYWORD, kw)
                    + "<" + type_tag + ">"
                    + make_ctag_str(COLOR_SYMBOL, "(") + operand
                    + make_ctag_str(COLOR_SYMBOL, ")"))
        idx = _line_of(sv, cast.index)
        if idx < 0 or text not in sv[idx].line:
            continue
        sv[idx].line = sv[idx].line.replace(text, new_text, 1)
        changed += 1
    return changed


# --- argument name annotations -----------------------------------------------

#: One named-argument annotation, exactly as Hex-Rays prints it.  A pseudo
#: address tag in the ``0x80000000`` range opens the annotation, the name and a
#: colon sit between the colour tags ``\x01\x04\x01\x36\x04`` and
#: ``\x02\x36:\x02\x04``, and a second pseudo tag ``0x80000000`` with an
#: optional trailing space closes it: the tag byte ``\x01`` with the address
#: colour code, ``(`` and the plain text ``000000008000000N``.
_NAMED_ARG_RE = re.compile(
    r"\x01\(0000000080000[0-9A-F]{3}"
    r"\x01\x04\x01\x36\x04([A-Za-z_]\w*)"
    r"\x02\x36:\x02\x04"
    r"\x01\(0000000080000000 ?"
)


def normalize_named_args(func, sv):
    """Drop the ``name:`` annotations Hex-Rays attaches to some arguments.

    The annotation only restates an argument name for the reader; it is not
    part of the expression and it cannot appear in C++ at all.  Deleting the
    unit is tag neutral: the pseudo address tags and the colour tags around the
    name go away together, and every other tag on the line keeps its byte for
    byte position relative to the remaining text (see DEVIATIONS in
    ``hexrays_cpp_reformatter.py`` on restoring colour from the original line).

    Returns the number of annotations removed.  The pass is idempotent: a line
    with no annotation left is never rewritten.
    """
    if func is None or sv is None:
        return 0
    try:
        changed = 0
        for i in range(sv.size()):
            line = sv[i].line
            new, n = _NAMED_ARG_RE.subn("", line)
            if not n:
                continue
            sv[i].line = new
            changed += n
        return changed
    except Exception as exc:
        ida_kernwin.msg(
            "[HexRays-CppFormatter] named-arg pass failed: %r\n" % (exc,)
        )
        return 0
