# Métrica de recuperação: corpus da biblioteca padrão do CPython 3.12

Método: compilar cada módulo original com o CPython 3.12, descompilar
o bytecode, ler a reconstrução e comparar as ASTs com as docstrings
removidas dos dois lados. A recuperação de comandos é a parcela dos
comandos originais cuja AST exata aparece na reconstrução
(interseção de multiconjuntos). Um comando recuperado numa forma
equivalente normalizada não conta, então o número é um piso.
Arquivos cuja reconstrução não pode ser lida contam como zero.

- Arquivos medidos: 11
- Recuperação exata de AST: 1 de 11 arquivos
- Reconstrução legível: 9 de 11 arquivos
- Completo sem barreira: 1 de 11 arquivos
- Recuperação de comandos: 1538 de 3998 comandos (38,5%)

| Módulo | Comandos | Recuperados | Recuperação | Exato | Legível | Completo |
| --- | ---: | ---: | ---: | --- | --- | --- |
| bisect.py | 49 | 49 | 100.0% | sim | yes | sim |
| heapq.py | 248 | 169 | 68.1% | não | sim | não |
| textwrap.py | 164 | 90 | 54.9% | não | sim | não |
| string.py | 149 | 115 | 77.2% | não | sim | não |
| calendar.py | 426 | 329 | 77.2% | não | sim | não |
| fractions.py | 394 | 242 | 61.4% | não | sim | não |
| json/decoder.py | 195 | 143 | 73.3% | não | sim | não |
| statistics.py | 493 | 386 | 78.3% | não | sim | não |
| urllib/parse.py | 608 | 0 | 0.0% | não | no | não |
| collections/__init__.py | 852 | 0 | 0.0% | não | no | não |
| random.py | 420 | 15 | 3.6% | não | sim | não |

## O que parou a recuperação

- 1x BUILD_TUPLE: em _splitpasswd: falta de operandos na pilha
- 1x BUILD_TUPLE: em _splitvalue: falta de operandos na pilha
- 1x EXTENDED_ARG: em Fraction: em Fraction.__new__: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em Fraction: em Fraction.__pow__: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em TextCalendar: em TextCalendar.formatyear: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em TextWrapper: em TextWrapper._wrap_chunks: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em main: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em merge: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: em py_scanstring: esta forma de instrução ainda não é reconstruída
- 1x EXTENDED_ARG: esta forma de instrução ainda não é reconstruída
- 1x FOR_ITER: em Calendar: em Calendar.itermonthdays4: a forma do alvo do laço for ainda não é reconstruída
- 1x FOR_ITER: em dedent: a forma do alvo do laço for ainda não é reconstruída
- 1x JUMP_BACKWARD: em _siftdown: salto para trás fora de um laço reconstruído
- 1x JUMP_BACKWARD: em _siftdown_max: salto para trás fora de um laço reconstruído
- 1x POP_JUMP_IF_FALSE: em Fraction: em Fraction.__eq__: condição composta com salto intermediário ainda não é reconstruída
- 1x POP_JUMP_IF_FALSE: em Fraction: em Fraction._richcmp: condição composta com salto intermediário ainda não é reconstruída
- 1x PUSH_EXC_INFO: em JSONArray: esta forma de instrução ainda não é reconstruída
- 1x RERAISE: em JSONDecoder: em JSONDecoder.raw_decode: esta forma de instrução ainda não é reconstruída
- 1x RERAISE: em JSONObject: esta forma de instrução ainda não é reconstruída
- 1x RERAISE: em urlencode: esta forma de instrução ainda não é reconstruída
- 1x STORE_SLICE: em UserList: em UserList.__init__: esta forma de instrução ainda não é reconstruída
- 1x STORE_SLICE: em urljoin: esta forma de instrução ainda não é reconstruída
- 1x SWAP: em Template: em Template.safe_substitute: em Template.safe_substitute.<locals>.convert: SWAP fora da pilha de operandos
- 1x SWAP: em _convert: SWAP fora da pilha de operandos
- 1x SWAP: em _exact_ratio: SWAP fora da pilha de operandos
- 1x SWAP: em _isfinite: SWAP fora da pilha de operandos
- 1x SWAP: em _mean_stdev: SWAP fora da pilha de operandos
- 1x SWAP: em correlation: SWAP fora da pilha de operandos

## Lendo o número

Módulos algorítmicos pequenos recuperam quase tudo. Módulos grandes
que usam construções fora do escopo atual, como padrões `match`
além de uma comparação simples e iteração assíncrona, param numa
barreira e mantêm só os comandos anteriores a ela, e uma
reconstrução que não pode ser lida pontua zero mesmo quando a maior
parte do módulo foi entendida. Formas normalizadas também pontuam
abaixo do valor semântico: um `elif` remontado como `if` aninhado é
código correto que esta métrica não conta como recuperado.
