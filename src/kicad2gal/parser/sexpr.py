from __future__ import annotations

from dataclasses import dataclass
from typing import Union

Atom = str
SExpr = Union[Atom, "SList"]


@dataclass
class SList:
    """Represents a parenthesized S-expression list: (head child1 child2 ...)."""

    items: list[SExpr]

    @property
    def tag(self) -> str:
        if self.items and isinstance(self.items[0], str):
            return self.items[0]
        return ""

    def find(self, tag: str) -> SList | None:
        for item in self.items[1:]:
            if isinstance(item, SList) and item.tag == tag:
                return item
        return None

    def find_all(self, tag: str) -> list[SList]:
        return [
            item
            for item in self.items[1:]
            if isinstance(item, SList) and item.tag == tag
        ]

    def get_str(self, index: int, default: str = "") -> str:
        if 0 <= index < len(self.items) and isinstance(self.items[index], str):
            return self.items[index]
        return default

    def get_float(self, index: int, default: float = 0.0) -> float:
        val = self.get_str(index)
        try:
            return float(val)
        except ValueError:
            return default


def parse_sexpr(text: str) -> SList:
    """Parses a KiCad 10 S-expression string into a nested SList tree."""
    tokens = _tokenize(text)
    stack: list[list[SExpr]] = [[]]

    for tok in tokens:
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) <= 1:
                raise ValueError("Unbalanced closing parenthesis in S-expression")
            completed = SList(stack.pop())
            stack[-1].append(completed)
        else:
            stack[-1].append(tok)

    if len(stack) != 1 or len(stack[0]) != 1 or not isinstance(stack[0][0], SList):
        raise ValueError("Invalid or incomplete root S-expression")
    return stack[0][0]


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch in ("(", ")"):
            tokens.append(ch)
            i += 1
        elif ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append("\n" if nxt == "n" else nxt)
                    i += 2
                elif c == '"':
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            tokens.append("".join(buf))
        else:
            start = i
            while i < n and not text[i].isspace() and text[i] not in ("(", ")", '"'):
                i += 1
            tokens.append(text[start:i])

    return tokens
