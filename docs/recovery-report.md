# Recovery metric: CPython 3.12 standard library corpus

Method: compile each original module with CPython 3.12, decompile
the bytecode, parse the reconstruction, and compare ASTs with
docstrings removed from both sides. Statement recovery is the
share of original statements whose exact AST appears in the
reconstruction (multiset intersection). A statement recovered in
a normalised equivalent form does not count, so the figure is a
floor. Files whose reconstruction does not parse count as zero.

- Files measured: 11
- Exact AST recovery: 1 of 11 files
- Parseable reconstruction: 9 of 11 files
- Complete without a barrier: 1 of 11 files
- Statement recovery: 1538 of 3998 statements (38.5%)

| Module | Statements | Recovered | Recovery | Exact | Parseable | Complete |
| --- | ---: | ---: | ---: | --- | --- | --- |
| bisect.py | 49 | 49 | 100.0% | yes | yes | yes |
| heapq.py | 248 | 169 | 68.1% | no | yes | no |
| textwrap.py | 164 | 90 | 54.9% | no | yes | no |
| string.py | 149 | 115 | 77.2% | no | yes | no |
| calendar.py | 426 | 329 | 77.2% | no | yes | no |
| fractions.py | 394 | 242 | 61.4% | no | yes | no |
| json/decoder.py | 195 | 143 | 73.3% | no | yes | no |
| statistics.py | 493 | 386 | 78.3% | no | yes | no |
| urllib/parse.py | 608 | 0 | 0.0% | no | no | no |
| collections/__init__.py | 852 | 0 | 0.0% | no | no | no |
| random.py | 420 | 15 | 3.6% | no | yes | no |

## What stopped recovery

- 1x BUILD_TUPLE: in _splitpasswd: operand stack underflow
- 1x BUILD_TUPLE: in _splitvalue: operand stack underflow
- 1x EXTENDED_ARG: in Fraction: in Fraction.__new__: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in Fraction: in Fraction.__pow__: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in TextCalendar: in TextCalendar.formatyear: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in TextWrapper: in TextWrapper._wrap_chunks: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in main: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in merge: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: in py_scanstring: this instruction form is not reconstructed yet
- 1x EXTENDED_ARG: this instruction form is not reconstructed yet
- 1x FOR_ITER: in Calendar: in Calendar.itermonthdays4: for loop target form is not reconstructed yet
- 1x FOR_ITER: in dedent: for loop target form is not reconstructed yet
- 1x JUMP_BACKWARD: in _siftdown: backward jump outside a reconstructed loop
- 1x JUMP_BACKWARD: in _siftdown_max: backward jump outside a reconstructed loop
- 1x POP_JUMP_IF_FALSE: in Fraction: in Fraction.__eq__: compound condition with an intermediate jump is not reconstructed yet
- 1x POP_JUMP_IF_FALSE: in Fraction: in Fraction._richcmp: compound condition with an intermediate jump is not reconstructed yet
- 1x PUSH_EXC_INFO: in JSONArray: this instruction form is not reconstructed yet
- 1x RERAISE: in JSONDecoder: in JSONDecoder.raw_decode: this instruction form is not reconstructed yet
- 1x RERAISE: in JSONObject: this instruction form is not reconstructed yet
- 1x RERAISE: in urlencode: this instruction form is not reconstructed yet
- 1x STORE_SLICE: in UserList: in UserList.__init__: this instruction form is not reconstructed yet
- 1x STORE_SLICE: in urljoin: this instruction form is not reconstructed yet
- 1x SWAP: in Template: in Template.safe_substitute: in Template.safe_substitute.<locals>.convert: SWAP outside the operand stack
- 1x SWAP: in _convert: SWAP outside the operand stack
- 1x SWAP: in _exact_ratio: SWAP outside the operand stack
- 1x SWAP: in _isfinite: SWAP outside the operand stack
- 1x SWAP: in _mean_stdev: SWAP outside the operand stack
- 1x SWAP: in correlation: SWAP outside the operand stack

## Reading the number

Small algorithmic modules recover almost completely. Large
modules that use constructs outside the current scope, such as
`match` patterns beyond a simple comparison and async iteration,
stop at a barrier and keep only the statements before it, and a
reconstruction that does not parse scores zero even when most of
the module was understood. Normalised forms also score below
their semantic value: an `elif` rebuilt as a nested `if` is
correct code that this metric does not count as recovered.

