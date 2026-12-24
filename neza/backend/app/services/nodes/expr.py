"""Safe numeric expression evaluator for the Python Code node.

Only arithmetic, comparisons, unary operators, and `abs(...)` are allowed; there
is no attribute/name access beyond the provided namespace, so arbitrary code
cannot be executed.
"""
from __future__ import annotations

import ast
import operator as op

_BINOPS = {
    ast.Add: op.add,
    ast.Sub: op.sub,
    ast.Mult: op.mul,
    ast.Div: op.truediv,
    ast.Pow: op.pow,
    ast.Mod: op.mod,
}
_UNARY = {ast.USub: op.neg, ast.UAdd: op.pos}
_CMPOPS = {
    ast.Gt: op.gt,
    ast.Lt: op.lt,
    ast.GtE: op.ge,
    ast.LtE: op.le,
    ast.Eq: op.eq,
    ast.NotEq: op.ne,
}


def safe_eval(expression: str, namespace: dict) -> float:
    tree = ast.parse(expression.strip() or "0", mode="eval")

    def _eval(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in namespace:
                return namespace[node.id]
            raise ValueError(f"unknown name: {node.id}")
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMPOPS:
            return float(_CMPOPS[type(node.ops[0])](_eval(node.left), _eval(node.comparators[0])))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "abs" and len(node.args) == 1:
            return float(abs(_eval(node.args[0])))
        raise ValueError("unsupported expression")

    return float(_eval(tree.body))