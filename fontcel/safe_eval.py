"""A small interpreter for glyph scripts.

Scripts are parsed with `ast` and walked here. They are never compiled or passed
to `exec`, so a script has no frames, code objects, modules or Python builtins to
climb out through. Two rules carry the safety:

* A name resolves only to a script variable or an entry in the table passed in.
* An attribute resolves only when its exact name is listed for that exact type.

Anything the interpreter does not recognise is refused.
"""

from __future__ import annotations

import ast
import math
import operator
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .errors import explain

# The clock stops a script first. This only bounds a clock that cannot be read.
MAX_STEPS = 50_000_000
MAX_ITEMS = 200_000
MAX_ALLOCATED = 20_000_000
MAX_DEPTH = 60
MAX_BITS = 4096

BINARY: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
}
UNARY: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
    ast.Invert: operator.invert,
}
COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}
# `str.format` and friends are absent because format strings can read attributes.
METHODS: dict[type, frozenset[str]] = {
    list: frozenset(
        [
            "append",
            "clear",
            "copy",
            "count",
            "extend",
            "index",
            "insert",
            "pop",
            "remove",
            "reverse",
        ]
    ),
    dict: frozenset(
        [
            "clear",
            "copy",
            "get",
            "items",
            "keys",
            "pop",
            "popitem",
            "setdefault",
            "update",
            "values",
        ]
    ),
    set: frozenset(
        [
            "add",
            "clear",
            "copy",
            "difference",
            "discard",
            "intersection",
            "issubset",
            "issuperset",
            "pop",
            "remove",
            "symmetric_difference",
            "union",
            "update",
        ]
    ),
    tuple: frozenset(["count", "index"]),
    str: frozenset(
        [
            "count",
            "endswith",
            "find",
            "index",
            "isalnum",
            "isalpha",
            "isdigit",
            "islower",
            "isspace",
            "isupper",
            "join",
            "lower",
            "lstrip",
            "replace",
            "rstrip",
            "split",
            "splitlines",
            "startswith",
            "strip",
            "title",
            "upper",
        ]
    ),
    int: frozenset(),
    float: frozenset({"is_integer"}),
}
SCALARS = (str, int, float, bool, type(None))


class ScriptError(ValueError):
    """The script did something the interpreter does not allow or could not do."""


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class Namespace:
    """Constants and functions reachable as `name.member`, and nothing else."""

    def __init__(self, label: str, members: Mapping[str, Any]) -> None:
        self.label, self.members = label, dict(members)


class _Scope:
    def __init__(self, parent: _Scope | None = None) -> None:
        self.names: dict[str, Any] = {}
        self.parent = parent

    def find(self, name: str) -> Any:
        scope: _Scope | None = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        raise KeyError(name)


class Interpreter:
    def __init__(
        self,
        names: Mapping[str, Any],
        objects: Mapping[type, frozenset[str]],
        *,
        shown: Mapping[type, frozenset[str]] | None = None,
        settable: Mapping[type, frozenset[str]] | None = None,
        seconds: float = 20.0,
    ) -> None:
        self.objects = {**METHODS, **objects}
        self.shown = dict(shown or {})
        self.settable = dict(settable or {})
        self.deadline = time.monotonic() + seconds
        self.seconds = seconds
        self.steps = self.depth = self.line = self.calls = self.allocated = 0
        self.printed: list[str] = []
        self.root = _Scope()
        self.root.names.update(self._builtins())
        self.root.names.update(names)

    def run(self, source: str) -> None:
        try:
            tree = ast.parse(source, filename="<fontcel-script>", mode="exec")
        except SyntaxError as exc:
            raise ScriptError(
                f"Script syntax error at line {exc.lineno}: {exc.msg}"
            ) from exc
        except (RecursionError, MemoryError, ValueError) as exc:
            raise ScriptError("The script is too deeply nested to read.") from exc
        try:
            self._body(tree.body, _Scope(self.root))
        except (_Break, _Continue):
            raise ScriptError("break and continue belong inside a loop.") from None
        except _Return:
            raise ScriptError("return belongs inside a function.") from None
        except ScriptError as exc:
            raise ScriptError(f"Script line {self.line}: {exc}") from exc
        except RecursionError as exc:
            raise ScriptError(f"Script line {self.line}: nested too deeply.") from exc
        except Exception as exc:
            text = explain(exc) or _describe(exc)
            raise ScriptError(f"Script line {self.line}: {text}") from exc

    # Limits

    def _tick(self, node: ast.AST) -> None:
        self.line = getattr(node, "lineno", self.line)
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise ScriptError(f"stopped after {MAX_STEPS:,} steps. Check the loops.")
        if self.steps % 256 == 0 and time.monotonic() > self.deadline:
            raise ScriptError(
                f"stopped after {self.seconds:g} seconds. Draw fewer glyphs per call."
            )

    def _checked(self, value: Any) -> Any:
        if isinstance(value, (str, list, tuple, dict, set)) and len(value) > MAX_ITEMS:
            raise ScriptError(f"made a value with more than {MAX_ITEMS:,} items.")
        if type(value) is int and value.bit_length() > MAX_BITS:
            raise ScriptError("made a number too large to use.")
        return value

    def _made(self, value: Any) -> Any:
        """Charge a newly built value against the whole script's memory budget."""
        if isinstance(value, (str, list, tuple, dict, set)):
            self._reserve(len(self._checked(value)))
        return value

    def _reserve(self, size: int) -> None:
        self.allocated += size
        if size > MAX_ITEMS * 10 or self.allocated > MAX_ALLOCATED:
            raise ScriptError("used too much memory.")

    def _items(self, value: Any) -> Iterator[Any]:
        if not isinstance(
            value,
            (
                str,
                list,
                tuple,
                dict,
                set,
                range,
                zip,
                enumerate,
                reversed,
                type({}.keys()),
                type({}.values()),
                type({}.items()),
                type(reversed([])),
            ),
        ):
            raise ScriptError(f"cannot loop over {_kind(value)}.")
        for count, item in enumerate(value):
            if count >= MAX_ITEMS:
                raise ScriptError(f"looped over more than {MAX_ITEMS:,} items.")
            yield item

    # Statements

    def _body(self, body: list[ast.stmt], scope: _Scope) -> None:
        for node in body:
            self._statement(node, scope)

    def _statement(self, node: ast.stmt, scope: _Scope) -> None:
        self._tick(node)
        match node:
            case ast.Expr():
                self._value(node.value, scope)
            case ast.Assign():
                value = self._value(node.value, scope)
                for target in node.targets:
                    self._assign(target, value, scope)
            case ast.AnnAssign():
                if node.value is not None:
                    self._assign(node.target, self._value(node.value, scope), scope)
            case ast.AugAssign():
                current = self._value(_as_load(node.target), scope)
                right = self._value(node.value, scope)
                self._assign(node.target, self._binary(node.op, current, right), scope)
            case ast.If():
                self._body(
                    node.body if self._value(node.test, scope) else node.orelse, scope
                )
            case ast.For():
                for item in self._items(self._value(node.iter, scope)):
                    self._tick(node)
                    self._assign(node.target, item, scope)
                    try:
                        self._body(node.body, scope)
                    except _Break:
                        break
                    except _Continue:
                        continue
                else:
                    self._body(node.orelse, scope)
            case ast.While():
                while self._value(node.test, scope):
                    self._tick(node)
                    try:
                        self._body(node.body, scope)
                    except _Break:
                        break
                    except _Continue:
                        continue
                else:
                    self._body(node.orelse, scope)
            case ast.FunctionDef():
                if node.decorator_list:
                    raise ScriptError("decorators are not available.")
                self._bind(
                    scope, node.name, self._function(node.name, node.args, node, scope)
                )
            case ast.Return():
                raise _Return(
                    self._value(node.value, scope) if node.value is not None else None
                )
            case ast.Assert():
                if not self._value(node.test, scope):
                    text = self._value(node.msg, scope) if node.msg else "failed"
                    raise ScriptError(f"assertion: {_text(text)}")
            case ast.Pass():
                pass
            case ast.Break():
                raise _Break
            case ast.Continue():
                raise _Continue
            case ast.Import() | ast.ImportFrom():
                raise ScriptError(
                    "import is not available. `font` and `math` are already there."
                )
            case _:
                raise ScriptError(f"{_syntax(node)} is not available in scripts.")

    def _bind(self, scope: _Scope, name: str, value: Any) -> None:
        if name.startswith("__"):
            raise ScriptError(f"the name {name!r} is not available.")
        scope.names[name] = value

    def _assign(self, target: ast.expr, value: Any, scope: _Scope) -> None:
        match target:
            case ast.Name():
                self._bind(scope, target.id, value)
            case ast.Tuple() | ast.List():
                values = list(self._items(value))
                stars = [
                    i for i, t in enumerate(target.elts) if isinstance(t, ast.Starred)
                ]
                wanted = len(target.elts)
                if stars:
                    at, spare = stars[0], len(values) - (wanted - 1)
                    if spare < 0:
                        raise ScriptError("not enough values to unpack.")
                    values = [
                        *values[:at],
                        values[at : at + spare],
                        *values[at + spare :],
                    ]
                if len(values) != wanted:
                    raise ScriptError(
                        f"expected {wanted} values to unpack and got {len(values)}."
                    )
                for item, got in zip(target.elts, values, strict=True):
                    inner = item.value if isinstance(item, ast.Starred) else item
                    self._assign(inner, got, scope)
            case ast.Subscript():
                owner = self._value(target.value, scope)
                if type(owner) not in (list, dict):
                    raise ScriptError(f"cannot set an item on {_kind(owner)}.")
                owner[self._index(target.slice, scope)] = value
                self._checked(owner)
            case ast.Attribute():
                owner = self._value(target.value, scope)
                if target.attr not in self.settable.get(type(owner), frozenset()):
                    raise ScriptError(f"cannot set .{target.attr} on {_kind(owner)}.")
                setattr(owner, target.attr, value)
            case _:
                raise ScriptError("cannot assign to that.")

    # Expressions

    def _value(self, node: ast.expr, scope: _Scope) -> Any:
        self._tick(node)
        self.depth += 1
        try:
            if self.depth > MAX_DEPTH * 8:
                raise ScriptError("nested too deeply.")
            return self._checked(self._evaluate(node, scope))
        finally:
            self.depth -= 1

    def _evaluate(self, node: ast.expr, scope: _Scope) -> Any:
        match node:
            case ast.Constant():
                if not isinstance(node.value, SCALARS):
                    raise ScriptError(f"{_kind(node.value)} is not available.")
                return node.value
            case ast.Name():
                try:
                    return scope.find(node.id)
                except KeyError:
                    raise ScriptError(f"the name {node.id!r} is not defined.") from None
            case ast.BinOp():
                return self._binary(
                    node.op,
                    self._value(node.left, scope),
                    self._value(node.right, scope),
                )
            case ast.UnaryOp():
                return UNARY[type(node.op)](self._value(node.operand, scope))
            case ast.BoolOp():
                stop_on = isinstance(node.op, ast.Or)
                result: Any = None
                for part in node.values:
                    result = self._value(part, scope)
                    if bool(result) is stop_on:
                        break
                return result
            case ast.Compare():
                left = self._value(node.left, scope)
                for op, part in zip(node.ops, node.comparators, strict=True):
                    right = self._value(part, scope)
                    _flat(left)
                    if not _quick_lookup(op, left, right):
                        _flat(right)
                    if not COMPARE[type(op)](left, right):
                        return False
                    left = right
                return True
            case ast.IfExp():
                chosen = node.body if self._value(node.test, scope) else node.orelse
                return self._value(chosen, scope)
            case ast.List():
                return self._sequence(node.elts, scope)
            case ast.Tuple():
                return tuple(self._sequence(node.elts, scope))
            case ast.Set():
                return set(self._sequence(node.elts, scope))
            case ast.Dict():
                made: dict[Any, Any] = {}
                for key, item in zip(node.keys, node.values, strict=True):
                    if key is None:
                        made.update(_mapping(self._value(item, scope)))
                    else:
                        made[self._value(key, scope)] = self._value(item, scope)
                return made
            case ast.ListComp() | ast.GeneratorExp():
                return list(self._comprehend(node.generators, [node.elt], scope))
            case ast.SetComp():
                return set(self._comprehend(node.generators, [node.elt], scope))
            case ast.DictComp():
                return dict(
                    self._comprehend(node.generators, [node.key, node.value], scope)
                )
            case ast.Subscript():
                owner = self._value(node.value, scope)
                if type(owner) not in (list, tuple, dict, str, range):
                    raise ScriptError(f"cannot read an item from {_kind(owner)}.")
                return owner[self._index(node.slice, scope)]
            case ast.Attribute():
                return self._attribute(self._value(node.value, scope), node.attr)
            case ast.Call():
                return self._call(node, scope)
            case ast.Lambda():
                return self._function("lambda", node.args, node.body, scope)
            case ast.JoinedStr():
                return "".join(
                    str(part.value)
                    if isinstance(part, ast.Constant)
                    else self._formatted(part, scope)
                    for part in node.values
                )
            case ast.NamedExpr():
                value = self._value(node.value, scope)
                self._assign(node.target, value, scope)
                return value
            case _:
                raise ScriptError(f"{_syntax(node)} is not available in scripts.")

    def _formatted(self, node: Any, scope: _Scope) -> str:
        value = self._value(node.value, scope)
        if node.conversion != -1 or not isinstance(value, SCALARS):
            return _text(value)
        spec = (
            self._evaluate(node.format_spec, scope)
            if node.format_spec is not None
            else ""
        )
        if any(int(run) > 200 for run in _numbers(spec)):
            raise ScriptError("that format width is too large.")
        return format(value, spec)

    def _sequence(self, nodes: list[ast.expr], scope: _Scope) -> list[Any]:
        made: list[Any] = []
        for item in nodes:
            if isinstance(item, ast.Starred):
                made.extend(self._items(self._value(item.value, scope)))
            else:
                made.append(self._value(item, scope))
            self._checked(made)
        return self._made(made)

    def _comprehend(
        self,
        generators: list[ast.comprehension],
        results: list[ast.expr],
        scope: _Scope,
    ) -> list[Any]:
        made: list[Any] = []
        inner = _Scope(scope)

        def walk(level: int) -> None:
            if level == len(generators):
                got = [self._value(part, inner) for part in results]
                made.append(got[0] if len(got) == 1 else tuple(got))
                self._checked(made)
                return
            part = generators[level]
            if part.is_async:
                raise ScriptError("async is not available in scripts.")
            for item in self._items(self._value(part.iter, inner)):
                self._assign(part.target, item, inner)
                if all(self._value(test, inner) for test in part.ifs):
                    walk(level + 1)

        walk(0)
        return self._made(made)

    def _index(self, node: ast.expr, scope: _Scope) -> Any:
        if isinstance(node, ast.Slice):
            return slice(
                *(
                    self._value(part, scope) if part is not None else None
                    for part in (node.lower, node.upper, node.step)
                )
            )
        return self._value(node, scope)

    def _binary(self, op: ast.operator, left: Any, right: Any) -> Any:
        kind = type(op)
        if kind not in BINARY:
            raise ScriptError(f"{_syntax(op)} is not available in scripts.")
        number = (int, float)
        both = isinstance(left, number) and isinstance(right, number)
        if kind is ast.Pow:
            if not both or abs(right) > 64 or abs(left) > 1e12:
                raise ScriptError("that power is too large.")
        elif kind is ast.Mult and not both:
            size, times = (left, right) if isinstance(right, int) else (right, left)
            if not isinstance(size, (str, list, tuple)) or not isinstance(times, int):
                raise ScriptError(f"cannot multiply {_kind(left)} by {_kind(right)}.")
            if len(size) * max(0, times) > MAX_ITEMS:
                raise ScriptError(f"made a value with more than {MAX_ITEMS:,} items.")
        elif kind is ast.Mod and not both:
            raise ScriptError("use an f-string to build text.")
        return self._made(BINARY[kind](left, right))

    def _attribute(self, owner: Any, name: str) -> Any:
        if type(owner) is Namespace:
            if name in owner.members:
                return owner.members[name]
            raise ScriptError(f"{owner.label}.{name} is not available.")
        allowed = self.objects.get(type(owner), frozenset())
        if name not in allowed:
            visible = self.shown.get(type(owner), allowed)
            known = f" It has: {', '.join(sorted(visible))}." if visible else ""
            raise ScriptError(f"{_kind(owner)} has no .{name} here.{known}")
        if type(owner) is str and name in ("join", "replace"):
            return self._text_method(owner, name)
        return getattr(owner, name)

    def _text_method(self, owner: str, name: str) -> Callable[..., str]:
        def joined(values: Any) -> str:
            parts = list(self._items(values))
            if not all(isinstance(part, str) for part in parts):
                raise ScriptError("join() needs text values.")
            self._reserve(sum(map(len, parts)) + len(owner) * len(parts))
            return owner.join(parts)

        def replaced(old: str, new: str) -> str:
            self._reserve(len(owner) + (owner.count(old) + 1) * len(new))
            return owner.replace(old, new)

        return joined if name == "join" else replaced

    def _call(self, node: ast.Call, scope: _Scope) -> Any:
        target = self._value(node.func, scope)
        if not callable(target) or isinstance(target, type):
            raise ScriptError(f"{_kind(target)} cannot be called.")
        args = self._sequence(node.args, scope)
        kwargs: dict[str, Any] = {}
        for item in node.keywords:
            if item.arg is None:
                kwargs.update(_mapping(self._value(item.value, scope)))
            else:
                kwargs[item.arg] = self._value(item.value, scope)
        result = target(*args, **kwargs)
        self.line = node.lineno
        # Growing a list in place skips the size check on new values.
        if (owner := getattr(target, "__self__", None)) is not None:
            self._checked(owner)
        if isinstance(result, (type({}.keys()), type({}.values()), type({}.items()))):
            result = list(result)
        return self._made(result)

    def _function(
        self,
        name: str,
        spec: ast.arguments,
        body: ast.FunctionDef | ast.expr,
        scope: _Scope,
    ) -> Callable[..., Any]:
        positional = [a.arg for a in (*spec.posonlyargs, *spec.args)]
        keyword = [a.arg for a in spec.kwonlyargs]
        fallback = {
            key: self._value(value, scope)
            for key, value in zip(
                positional[len(positional) - len(spec.defaults) :],
                spec.defaults,
                strict=True,
            )
        } | {
            key: self._value(value, scope)
            for key, value in zip(keyword, spec.kw_defaults, strict=True)
            if value is not None
        }

        def call(*args: Any, **kwargs: Any) -> Any:
            local = _Scope(scope)
            given = dict(zip(positional, args, strict=False))
            spare = args[len(positional) :]
            if spare and spec.vararg is None:
                raise ScriptError(f"{name}() takes {len(positional)} arguments.")
            extra: dict[str, Any] = {}
            for key, value in kwargs.items():
                if key in given:
                    raise ScriptError(f"{name}() got {key!r} twice.")
                if key in positional or key in keyword:
                    given[key] = value
                elif spec.kwarg is not None:
                    extra[key] = value
                else:
                    raise ScriptError(f"{name}() has no argument {key!r}.")
            for key in (*positional, *keyword):
                if key not in given and key not in fallback:
                    raise ScriptError(f"{name}() needs the argument {key!r}.")
                self._bind(local, key, given.get(key, fallback.get(key)))
            if spec.vararg is not None:
                self._bind(local, spec.vararg.arg, spare)
            if spec.kwarg is not None:
                self._bind(local, spec.kwarg.arg, extra)
            if self.calls >= MAX_DEPTH:
                raise ScriptError(f"{name}() calls itself too many times.")
            self.calls += 1
            try:
                if isinstance(body, ast.FunctionDef):
                    self._body(body.body, local)
                    return None
                return self._value(body, local)
            except _Return as done:
                return done.value
            finally:
                self.calls -= 1

        return call

    # Builtins. Each is a plain function, so no type object is ever handed out.

    def _builtins(self) -> dict[str, Any]:
        items = self._items

        def ranged(*parts: int) -> range:
            made = range(*parts)
            if len(made) > MAX_ITEMS:
                raise ScriptError(f"range() is longer than {MAX_ITEMS:,}.")
            return made

        def ordered(values: Any, *, key: Any = None, reverse: bool = False) -> list:
            made = list(items(values))
            for item in made:
                _flat(item)
            return sorted(made, key=key, reverse=bool(reverse))

        def extreme(pick: Callable[..., Any]) -> Callable[..., Any]:
            def chosen(*values: Any, **options: Any) -> Any:
                if set(options) - {"key", "default"}:
                    raise ScriptError("use only key= and default= here.")
                pool = list(items(values[0])) if len(values) == 1 else list(values)
                for item in pool:
                    _flat(item)
                return pick(pool, **options)

            return chosen

        def total(values: Any, start: float = 0) -> Any:
            made = list(items(values))
            if not all(isinstance(v, (int, float)) for v in (*made, start)):
                raise ScriptError("sum() adds numbers only.")
            return sum(made, start)

        def show(*values: Any, **_options: Any) -> None:
            if len(self.printed) < 100:
                self.printed.append(" ".join(_text(v) for v in values)[:500])

        def whole(value: Any = 0) -> int:
            if not isinstance(value, SCALARS) or (
                isinstance(value, str) and len(value) > 400
            ):
                raise ScriptError(f"cannot make a whole number from {_kind(value)}.")
            return int(value)  # type: ignore[arg-type]

        def decimal(value: Any = 0.0) -> float:
            if not isinstance(value, SCALARS):
                raise ScriptError(f"cannot make a number from {_kind(value)}.")
            return float(value)  # type: ignore[arg-type]

        def size(value: Any) -> int:
            if not isinstance(value, (str, list, tuple, dict, set, range)):
                raise ScriptError(f"{_kind(value)} has no length.")
            return len(value)

        kinds = {
            "bool": bool,
            "dict": dict,
            "float": float,
            "int": int,
            "list": list,
            "set": set,
            "str": str,
            "tuple": tuple,
        }

        def is_kind(value: Any, kind: Any) -> bool:
            wanted = kind if isinstance(kind, tuple) else (kind,)
            names = [n for n in kinds if any(table[n] is k for k in wanted)]
            if len(names) != len(wanted):
                raise ScriptError(f"isinstance() checks only {', '.join(kinds)}.")
            return isinstance(value, tuple(kinds[n] for n in names))

        table: dict[str, Any] = {
            "abs": lambda value: abs(value),
            "all": lambda values: all(items(values)),
            "any": lambda values: any(items(values)),
            "bool": lambda value=False: bool(value),
            "chr": lambda value: chr(value),
            "dict": lambda *pairs, **named: {
                **(
                    dict(
                        _mapping(pairs[0])
                        if type(pairs[0]) is dict
                        else [tuple(items(p)) for p in items(pairs[0])]
                    )
                    if pairs
                    else {}
                ),
                **named,
            },
            "divmod": lambda a, b: divmod(a, b),
            "enumerate": lambda values, start=0: [
                (start + i, v) for i, v in enumerate(items(values))
            ],
            "filter": lambda test, values: [
                v for v in items(values) if (test(v) if test else v)
            ],
            "float": decimal,
            "int": whole,
            "isinstance": is_kind,
            "len": size,
            "list": lambda values=(): list(items(values)),
            "map": lambda fn, *values: [
                fn(*row) for row in zip(*(list(items(v)) for v in values), strict=False)
            ],
            "max": extreme(max),
            "min": extreme(min),
            "ord": lambda value: ord(value),
            "pow": lambda a, b: self._binary(ast.Pow(), a, b),
            "print": show,
            "range": ranged,
            "reversed": lambda values: list(items(values))[::-1],
            "round": lambda value, digits=None: round(value, digits),
            "set": lambda values=(): set(items(values)),
            "sorted": ordered,
            "str": _text,
            "sum": total,
            "tuple": lambda values=(): tuple(items(values)),
            "zip": lambda *values: list(
                zip(*(list(items(v)) for v in values), strict=False)
            ),
        }
        return table


MATH = Namespace(
    "math",
    {
        name: getattr(math, name)
        for name in [
            "acos",
            "asin",
            "atan",
            "atan2",
            "ceil",
            "copysign",
            "cos",
            "degrees",
            "dist",
            "e",
            "exp",
            "fabs",
            "floor",
            "fmod",
            "hypot",
            "inf",
            "isclose",
            "isfinite",
            "log",
            "log10",
            "log2",
            "pi",
            "pow",
            "radians",
            "sin",
            "sqrt",
            "tan",
            "tau",
            "trunc",
        ]
    },
)


def _numbers(spec: str) -> list[str]:
    return "".join(c if c in "0123456789" else " " for c in spec).split()


def _as_load(node: ast.expr) -> ast.expr:
    """Read the current value of an augmented-assignment target."""
    if not isinstance(node, (ast.Name, ast.Subscript, ast.Attribute)):
        raise ScriptError("cannot assign to that.")
    return node


def _mapping(value: Any) -> dict[Any, Any]:
    if type(value) is not dict:
        raise ScriptError(f"expected a dict and got {_kind(value)}.")
    return value


def _quick_lookup(op: ast.cmpop, left: Any, right: Any) -> bool:
    """A hash lookup, or a plain value searched for in one bounded container."""
    if not isinstance(op, (ast.In, ast.NotIn)):
        return False
    return type(right) in (dict, set) or (
        isinstance(left, SCALARS) and type(right) in (list, tuple)
    )


def _flat(value: Any, budget: int = 2000) -> int:
    """Refuse to compare nested values so large that one comparison could hang."""
    if type(value) in (list, tuple, set, dict):
        for item in value.values() if type(value) is dict else value:
            budget = _flat(item, budget - 1)
            if budget < 0:
                raise ScriptError("those values are too large to compare.")
    return budget


def _text(value: Any, room: int = 400) -> str:
    """Plain text for scalars and small containers. Objects show only their type."""
    if isinstance(value, SCALARS):
        return str(value)
    if room <= 0:
        return "…"
    parts: list[str] = []
    if type(value) in (list, tuple, set, dict):
        for item in value.items() if type(value) is dict else value:
            parts.append(_text(item, room // 2))
            if sum(map(len, parts)) > room:
                parts.append("…")
                break
        return f"[{', '.join(parts)}]"
    return _kind(value)


def _kind(value: Any) -> str:
    if value is None:
        return "None"
    if type(value) is Namespace:
        return value.label
    name = type(value).__name__
    return {
        "function": "a function",
        "builtin_function_or_method": "a function",
        "method": "a method",
        "str": "text",
        "int": "a number",
        "float": "a number",
    }.get(name, name)


def _syntax(node: ast.AST) -> str:
    return {
        "Global": "global",
        "Nonlocal": "nonlocal",
        "ClassDef": "class",
        "Try": "try",
        "With": "with",
        "Delete": "del",
        "Raise": "raise",
        "AsyncFunctionDef": "async",
        "Await": "await",
        "Yield": "yield",
        "YieldFrom": "yield",
        "Match": "match",
    }.get(type(node).__name__, type(node).__name__)


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"
