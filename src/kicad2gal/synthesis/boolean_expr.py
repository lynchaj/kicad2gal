from __future__ import annotations

from dataclasses import dataclass
from itertools import product
import re

@dataclass(frozen=True)
class BoolNode:
    op: str  # "VAR", "CONST", "NOT", "AND", "OR", "XOR"
    val: str | bool = ""
    args: tuple[BoolNode, ...] = ()

def var(name: str) -> BoolNode:
    return BoolNode(op="VAR", val=name)

def const(value: bool) -> BoolNode:
    return BoolNode(op="CONST", val=value)

def parse_equation_rhs(expr_str: str, pin_map: dict[str, BoolNode]) -> BoolNode:
    """Parses a device YAML equation RHS (e.g. '!(A & B)') into a BoolNode AST."""
    tokens = re.findall(r"Net-\([^)]+\)|[A-Za-z0-9_~{}:/.#+-]+|[!&|^()]", expr_str)
    pos = 0

    def parse_or() -> BoolNode:
        nonlocal pos
        node = parse_xor()
        while pos < len(tokens) and tokens[pos] == "|":
            pos += 1
            node = BoolNode("OR", args=(node, parse_xor()))
        return node

    def parse_xor() -> BoolNode:
        nonlocal pos
        node = parse_and()
        while pos < len(tokens) and tokens[pos] == "^":
            pos += 1
            node = BoolNode("XOR", args=(node, parse_and()))
        return node

    def parse_and() -> BoolNode:
        nonlocal pos
        node = parse_unary()
        while pos < len(tokens) and tokens[pos] == "&":
            pos += 1
            node = BoolNode("AND", args=(node, parse_unary()))
        return node

    def parse_unary() -> BoolNode:
        nonlocal pos
        if pos < len(tokens) and tokens[pos] == "!":
            pos += 1
            return BoolNode("NOT", args=(parse_unary(),))
        return parse_primary()

    def parse_primary() -> BoolNode:
        nonlocal pos
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            inner = parse_or()
            if pos < len(tokens) and tokens[pos] == ")":
                pos += 1
            return inner
        pos += 1
        if tok in ("0", "FALSE"):
            return const(False)
        if tok in ("1", "TRUE"):
            return const(True)
        return pin_map.get(tok, var(tok))

    return parse_or()

def collect_vars(node: BoolNode) -> list[str]:
    found: set[str] = set()

    def walk(n: BoolNode) -> None:
        if n.op == "VAR" and isinstance(n.val, str):
            found.add(n.val)
        for arg in n.args:
            walk(arg)

    walk(node)
    return sorted(found)

def eval_node(node: BoolNode, env: dict[str, bool]) -> bool:
    if node.op == "CONST":
        return bool(node.val)
    if node.op == "VAR":
        return env[str(node.val)]
    if node.op == "NOT":
        return not eval_node(node.args[0], env)
    if node.op == "AND":
        return eval_node(node.args[0], env) and eval_node(node.args[1], env)
    if node.op == "OR":
        return eval_node(node.args[0], env) or eval_node(node.args[1], env)
    if node.op == "XOR":
        return eval_node(node.args[0], env) ^ eval_node(node.args[1], env)
    raise ValueError(f"Unsupported Boolean operator: {node.op}")

def _simplify_ast(node: BoolNode) -> BoolNode:
    """Applies De Morgan's laws and constant folding to push NOTs down to literals."""
    if node.op in ("VAR", "CONST"):
        return node
    if node.op == "NOT":
        inner = _simplify_ast(node.args[0])
        if inner.op == "CONST":
            return const(not bool(inner.val))
        if inner.op == "NOT":
            return inner.args[0]
        if inner.op == "AND":
            return _simplify_ast(BoolNode("OR", args=(BoolNode("NOT", args=(inner.args[0],)), BoolNode("NOT", args=(inner.args[1],)))))
        if inner.op == "OR":
            return _simplify_ast(BoolNode("AND", args=(BoolNode("NOT", args=(inner.args[0],)), BoolNode("NOT", args=(inner.args[1],)))))
        if inner.op == "XOR":
            return _simplify_ast(BoolNode("XOR", args=(BoolNode("NOT", args=(inner.args[0],)), inner.args[1])))
        return BoolNode("NOT", args=(inner,))
    if node.op in ("AND", "OR"):
        a = _simplify_ast(node.args[0])
        b = _simplify_ast(node.args[1])
        if node.op == "AND":
            if a.op == "CONST":
                return b if a.val else const(False)
            if b.op == "CONST":
                return a if b.val else const(False)
        else:
            if a.op == "CONST":
                return const(True) if a.val else b
            if b.op == "CONST":
                return const(True) if b.val else a
        return BoolNode(node.op, args=(a, b))
    if node.op == "XOR":
        a = _simplify_ast(node.args[0])
        b = _simplify_ast(node.args[1])
        return BoolNode("XOR", args=(a, b))
    return node

def _prune_sop(terms: list[frozenset[str]]) -> list[frozenset[str]]:
    """Deduplicates and absorbs redundant product terms (A | A&B -> A, A | !A -> 1) in-flight."""
    if not terms:
        return []
    unique = sorted(set(terms), key=len)
    if len(unique[0]) == 0:
        return [frozenset()]
    singletons = {next(iter(t)) for t in unique if len(t) == 1}
    if any((lit[1:] if lit.startswith("!") else f"!{lit}") in singletons for lit in singletons):
        return [frozenset()]
    minimal: list[frozenset[str]] = []
    for term in unique:
        if any(existing.issubset(term) for existing in minimal):
            continue
        minimal.append(term)
        if len(minimal) > 2048:
            break
    return minimal


def _ast_to_sop_sets(node: BoolNode, memo: dict[int, list[frozenset[str]]] | None = None) -> list[frozenset[str]]:
    """Distributes AND over OR with memoization and in-flight absorption to prevent exponential blowup."""
    if memo is None:
        memo = {}
    nid = id(node)
    if nid in memo:
        return memo[nid]

    res: list[frozenset[str]]
    if node.op == "CONST":
        res = [frozenset()] if node.val else []
    elif node.op == "VAR":
        res = [frozenset([str(node.val)])]
    elif node.op == "NOT" and node.args[0].op == "VAR":
        res = [frozenset([f"!{node.args[0].val}"])]
    elif node.op == "OR":
        res = _prune_sop(_ast_to_sop_sets(node.args[0], memo) + _ast_to_sop_sets(node.args[1], memo))
    elif node.op == "AND":
        left = _ast_to_sop_sets(node.args[0], memo)
        right = _ast_to_sop_sets(node.args[1], memo)
        if not left or not right:
            res = []
        else:
            combined: list[frozenset[str]] = []
            for l_term, r_term in product(left, right):
                merged = l_term | r_term
                if any((lit[1:] if lit.startswith("!") else f"!{lit}") in merged for lit in merged):
                    continue
                combined.append(merged)
                if len(combined) > 8192:
                    combined = _prune_sop(combined)
            res = _prune_sop(combined)
    elif node.op == "XOR":
        a, b = node.args
        expanded = BoolNode(
            "OR",
            args=(
                BoolNode("AND", args=(a, _simplify_ast(BoolNode("NOT", args=(b,))))),
                BoolNode("AND", args=(_simplify_ast(BoolNode("NOT", args=(a,))), b)),
            ),
        )
        res = _ast_to_sop_sets(expanded, memo)
    else:
        res = []

    memo[nid] = res
    return res

def minimize_to_sop(node: BoolNode) -> tuple[list[str], list[str]]:
    """Returns (active_input_vars, minimized_sop_terms) in CUPL/GALasm syntax."""
    simp = _simplify_ast(node)
    if simp.op == "CONST":
        return [], (["'b'1"] if simp.val else ["'b'0"])

    raw_terms = _ast_to_sop_sets(simp)
    if not raw_terms:
        return [], ["'b'0"]

    # Remove duplicates, tautologies (A | !A -> 1), and absorbed terms (A | (A & B) -> A)
    unique_terms = sorted(set(raw_terms), key=len)
    singletons = {next(iter(t)) for t in unique_terms if len(t) == 1}
    if any((lit[1:] if lit.startswith("!") else f"!{lit}") in singletons for lit in singletons):
        return [], ["'b'1"]
    minimal: list[frozenset[str]] = []
    for term in unique_terms:
        if any(existing.issubset(term) for existing in minimal):
            continue
        minimal.append(term)

    if any(len(t) == 0 for t in minimal):
        return [], ["'b'1"]

    active_vars = sorted({lit[1:] if lit.startswith("!") else lit for t in minimal for lit in t})
    sop_strs = sorted(" & ".join(sorted(t)) for t in minimal)
    return active_vars, sop_strs
