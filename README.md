# descompilador-python

Um descompilador de bytecode Python construído em fases, só com a
biblioteca padrão do Python. O objetivo é recuperar código-fonte
legível de arquivos `.pyc` compilados, com uma medição honesta de
quanto de um programa real é de fato recuperado, em vez de uma
demonstração que só funciona em exemplos de brinquedo.

## Estado

As 6 fases estão implementadas. O projeto está completo na versão
1.0.0, com os limites medidos e declarados abaixo, em vez de
escondidos.

Fase 1, a base que todas as fases seguintes consomem:

- Leitor de `.pyc` com validação completa do cabeçalho (PEP 552):
  número mágico, flags de invalidação por data e por hash, data do
  código-fonte, tamanho do código-fonte e hash do código-fonte. Um
  arquivo compilado por outra versão do CPython é recusado com os
  dois valores mágicos nomeados, porque bytecode não é portável
  entre versões e adivinhar produziria saída plausível, mas errada.
- Decodificador de instruções com operandos resolvidos contra as
  tabelas do objeto de código (constantes, nomes, locais,
  comparações), destinos de salto como deslocamentos, uma categoria
  geral por opcode e o efeito líquido na pilha.
- Blocos básicos e arestas de fluxo de controle que distinguem a
  queda natural dos saltos tomados, incluindo arestas para trás nos
  laços.
- Análise recursiva dos objetos de código aninhados (funções,
  classes, comprehensions) com relatório estruturado, histograma de
  opcodes e desmontagem em texto.
- Linha de comando para entradas `.pyc` e `.py`, com saída JSON.

Fase 2, reconstrução de expressões a partir da pilha de operandos:

- Um simulador de pilha percorre um objeto de código guardando
  árvores de expressão em vez de valores. Cargas empilham folhas,
  operadores as combinam e armazenamentos viram comandos:
  atribuições (incluindo encadeada, tupla, desempacotamento com alvo
  com estrela, anotada e aumentada), comandos de expressão,
  `return`, `del`, `raise` e imports.
- A renderização segue a precedência e a associatividade dos
  operadores do Python, então parênteses aparecem exatamente onde
  removê-los mudaria o sentido: `(a + b) * c`, `a - (b - c)`,
  `-a ** 2`, `not (a and b)`. A suíte de testes lê a saída
  renderizada de volta e compara as ASTs.
- Operadores de curto-circuito são reconstruídos a partir dos
  padrões do compilador: `and`/`or` a partir de `COPY` mais um salto
  condicional, e comparações encadeadas como `a < b <= c` a partir
  da sequência `SWAP`/`COPY`/`COMPARE_OP`, incluindo o bloco de
  continuação duplicado que o compilador emite para o caminho falso.
- Chamadas com argumentos posicionais, nomeados, `*args` e
  `**kwargs`, chamadas de método, acesso a atributo e a índice com
  fatias, exibições de lista/tupla/conjunto/dicionário com
  desempacotamento, f-strings com conversões e especificações de
  formato, atribuições walrus, `await` e laços de envio do
  `yield from`.

Fase 3, reconstrução do fluxo de controle:

- `if`/`elif`/`else` a partir dos saltos condicionais, incluindo
  condições compostas (`and`, `or`, `not`, `is None`, comparações
  encadeadas, walrus) remontadas a partir da cadeia de saltos que o
  compilador emite para elas.
- Laços `while` e `for` com `else`, `break` e `continue`,
  reconhecidos pelos saltos para trás e, no `for`, pelo protocolo
  do iterador (`GET_ITER`/`FOR_ITER`/`END_FOR`).
- `try`/`except`/`else`/`finally` a partir da tabela de exceções
  (`co_exceptiontable`), incluindo tratadores nus e tipados, alvos
  com `as`, tries aninhados e `break`/`continue`/`return` saindo de
  um tratador ou de um bloco `finally`.
- Comandos `with` (um item e vários itens), `assert` e expressões
  condicionais cujos ramos se encontram num salto de junção.
- O compilador duplica continuações curtas depois de um ramo em vez
  de saltar para um ponto de junção. Sufixos idênticos de comandos
  nos dois caminhos são reconhecidos como essa continuação duplicada
  e emitidos uma vez, depois da construção.

Fase 4, funções, classes e comprehensions:

- Um valor de `MAKE_FUNCTION` guardado sob um nome vira um comando
  `def` ou `async def` com o corpo encaixado, recursivamente, então
  funções aninhadas e closures aninham em qualquer profundidade. A
  assinatura é remontada a partir do objeto de código mais os
  valores padrão, padrões nomeados e anotações empilhados antes do
  `MAKE_FUNCTION`: parâmetros só posicionais e só nomeados,
  `*args`, `**kwargs`, anotações e a anotação de retorno.
  Docstrings são recuperadas, e uma declaração `global` ou
  `nonlocal` é recuperada a partir dos armazenamentos que a exigem.
  Chamadas de decorador viram linhas de decorador, e um lambda é
  renderizado em linha.
- A chamada `__build_class__` vira um comando `class` com bases e
  palavras-chave de classe (`metaclass=...`), o corpo da classe
  encaixado sem o prólogo `__module__`/`__qualname__`, métodos e
  classes aninhadas incluídos, e o `super()` sem argumentos
  recuperado a partir de `LOAD_SUPER_ATTR`.
- Comprehensions de lista, conjunto e dicionário são embutidas pelo
  CPython 3.12 (PEP 709): o prólogo de variáveis salvas é
  reconhecido e as cláusulas são remontadas a partir do bytecode do
  laço, incluindo vários `for`, cláusulas `if` com condições
  compostas, alvos em tupla, alvos walrus e comprehensions
  aninhadas. Uma expressão geradora mantém o próprio objeto de
  código; o aninhamento `for`/`if`/`yield` dela é dobrado de volta
  em cláusulas.

Algumas formas compilam para bytecode que não determina uma leitura
estruturada única e são normalizadas para uma forma equivalente: um
`else` de laço sem `break` vira a continuação depois do laço, uma
expressão condicional com continuação duplicada vira `if`/`else`,
itens `with` aninhados se fundem num comando só, um
`if a and b` de comprehension vira `if a if b`, e uma declaração
`global` ou `nonlocal` para um nome que só é lido não é escrita de
volta. Anotações de variáveis locais são apagadas pelo compilador e
não podem ser recuperadas. O que ainda não é recuperado é relatado,
nunca adivinhado: padrões `match` além de uma comparação simples,
iteração assíncrona (incluindo comprehensions assíncronas),
parâmetros genéricos de tipo (`def f[T](...)`) e condições compostas
de comprehension cujos saltos caem num segmento intermediário param
a reconstrução numa barreira, mantendo os comandos anteriores a ela.

Fase 5, a métrica de recuperação:

- `python -m descompilador stdlib --metric` compila um corpus fixo
  de 11 módulos da biblioteca padrão do CPython 3.12, descompila
  cada um e compara as ASTs. O corpus foi fixado antes de medir e
  inclui módulos que devem falhar, então o total não pode ser
  inflado por seleção. O mesmo comando mede qualquer diretório ou
  arquivo, então o número pode ser conferido contra código que o
  autor não escolheu.
- Três números são relatados: recuperação exata de AST,
  reconstrução legível e recuperação de comandos, a parcela dos
  comandos originais cuja AST exata voltou. Um comando recuperado
  numa forma equivalente normalizada não conta, e uma reconstrução
  que não pode ser lida pontua zero, então o número principal é um
  piso.
- Resultado medido no corpus fixo: **1.538 de 3.998 comandos
  recuperados (38,5%)**, 9 de 11 módulos legíveis, 1 de 11 exato e
  completo. Módulos algorítmicos pequenos recuperam quase tudo
  (`bisect.py` é exato, com 100%); módulos grandes param em
  barreiras, e `urllib/parse.py` e `collections/__init__.py`
  produzem saída que não pode ser lida e por isso pontuam zero. A
  tabela completa, o método e o histograma de barreiras estão em
  [docs/recovery-report.md](docs/recovery-report.md).

Fase 6, a tela lado a lado:

- [docs/index.html](docs/index.html) é uma página estática, em
  JavaScript puro, mostrando o bytecode ao lado do código
  reconstruído em cinco exemplos, com o original disponível sob
  demanda, filtro de bytecode, quebra de linhas e cópia. Os dados da
  demonstração são gerados por `tools/build_demo.py` a partir do
  próprio descompilador, e um teste falha se os dados da página
  divergirem da saída real do descompilador. Um exemplo é um comando
  `match` que para numa barreira, mostrado como barreira.
- Demonstração publicada:
  https://euowender.github.io/descompilador-python/

## Roteiro

1. Leitor de `.pyc` e desmontador com testes e CI. **Pronto.**
2. Reconstrução de expressões a partir da pilha de operandos. **Pronto.**
3. Reconstrução do fluxo de controle (`if`, `while`, `for`, `try`). **Pronto.**
4. Funções, classes e comprehensions. **Pronto.**
5. Métrica de recuperação contra um corpus de programas reais, com
   relatório honesto do que não é recuperado. **Pronto.**
6. Tela de bytecode e código reconstruído lado a lado. **Pronto.**

## Uso

```bash
PYTHONPATH=src python -m descompilador module.pyc
PYTHONPATH=src python -m descompilador module.pyc --json
PYTHONPATH=src python -m descompilador module.pyc --header
PYTHONPATH=src python -m descompilador module.pyc --source
PYTHONPATH=src python -m descompilador module.py --source
PYTHONPATH=src python -m descompilador stdlib --metric
PYTHONPATH=src python -m descompilador path/to/dir --metric --json
```

`--source` imprime o módulo reconstruído com os corpos de função e
classe encaixados no código que os envolve. O relatório JSON traz a
mesma reconstrução em `code.expressions`, com uma flag `complete` e
a lista de instruções não suportadas quando uma barreira parou a
recuperação.

Exemplo, a partir do módulo de amostra incluído:

```text
def classify(value):
    if value > 0:
        return 'positive'
    if value < 0:
        return 'negative'
    return 'zero'
def total(values):
    result = 0
    for value in values:
        result += value
    return result
```

## Nota de segurança

A carga útil de um `.pyc` é dado serializado com `marshal`, e
`marshal` não é um formato seguro para entrada não confiável. Só
abra arquivos `.pyc` de fontes em que você já confia. A validação do
cabeçalho recusa bytecode de outra versão, mas não torna um arquivo
hostil seguro.

## Testes

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

A suíte cobre a leitura do cabeçalho nos dois modos de invalidação,
recusa de número mágico estranho, cargas corrompidas e que não são
código, resolução de operandos, destinos de salto, divisão em
blocos, arestas de fluxo de controle (incluindo arestas para trás
de laço), objetos de código aninhados, todos os modos e caminhos de
erro da linha de comando, e a reconstrução de expressões: idas e
voltas de precedência conferidas lendo o código renderizado de volta
para uma AST igual, curto-circuito e comparações encadeadas,
chamadas, coleções, f-strings, imports, trocas em tupla e
await/yield-from; e a reconstrução do fluxo de controle:
`if`/`elif`/`else`, condições compostas, `while`/`for` com
`else`/`break`/`continue`, `try`/`except`/`else`/`finally`, `with`,
`assert` e expressões condicionais, com ida e volta por AST, mais um
teste semântico que executa um corpo de função reconstruído contra o
original; e definições: assinaturas, decoradores, classes com
`super()`, closures, lambdas, comprehensions e expressões
geradoras, com ida e volta por AST, mais um teste semântico que
executa um módulo reconstruído; a métrica de recuperação, incluindo
a regra de que formas normalizadas não contam como exatas e de que
o corpus fixo da biblioteca padrão está presente; e a página de
demonstração, cujos dados precisam bater com a saída viva do
descompilador e declarar o exemplo de barreira.

## Requisitos

Python 3.12, só biblioteca padrão. Bytecode produzido por outras
versões é recusado por projeto; suportar várias versões significa
uma tabela de opcodes por versão, o que é trabalho futuro, não uma
alternativa silenciosa.
