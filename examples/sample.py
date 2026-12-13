"""Sample input for the disassembler.

Compile it and inspect the result:

    python -m compileall examples/sample.py
    PYTHONPATH=src python -m descompilador examples/__pycache__/sample.cpython-312.pyc
"""


def classify(value):
    if value > 0:
        return "positive"
    elif value < 0:
        return "negative"
    return "zero"


def total(values):
    result = 0
    for value in values:
        result += value
    return result
