# Evals do agente

- `casos.yaml`: 39 casos (30 numéricos, 5 de texto, 4 recusas; os 4 últimos são `doc_`, sobre o texto da LOA 2023). O gabarito é SQL direto em `raw.*`.
- `rodar.py`: roda o agente, pontua e salva em `resultados/` (inclusive as rodadas que pioraram).
- Métricas: acerto, acerto do LLM sem guardrail, tool correta, respostas com número sem suporte
  nas tools (alucinação numérica) e guardrail acionado.

## Histórico (modelo `qwen2.5:7b` via Ollama, temperatura 0, RTX 3060)

O conjunto de casos é **o mesmo** em todas as rodadas, com uma exceção registrada: em
`desp_educacao_dezembro`, `despesas_orgaos` foi aceito como tool válida depois da rodada 1.

| # | Mudança | Prompt | Rep. | Acerto | Sem suporte | Arquivo |
|---|---|---|---:|---:|---:|---|
| 1 | baseline | v1 | 1 | 90,0% | 0 | `20261101-1336_*` |
| 2 | `ano` exposto nas tools + busca de credor + prompt maior | v2¹ | 1 | 76,7% | 1 | `20261101-1341_*` |
| 3a | A/B só do prompt, com a API da rodada 2 | v1 | 3 | 78,9% (76,7–80,0) | 1 | `20261101-1348_*` |
| 3b | idem | v2 | 3 | 76,7% (76,7–76,7) | 1 | `20261101-1350_*` |
| 4 | `ano` **fora** das tools + `anos_dos_dados` em toda resposta | v1 | 3 | 96,7% (96,7–96,7) | 0 | `20261101-1424_*` |
| 5 | + guardrail determinístico de ano | v1 | 3 | **100% (LLM sozinho: 96,7%)** | 0 | `20261101-1429_*` |

### Modelo na nuvem (Gemini) e ajuste do comparativo

| # | Modelo | Mudança | Rep. | Acerto | Sem guardrail | Sem suporte | Arquivo |
|---|---|---|---:|---:|---:|---:|---|
| 6 | gemini-3.5-flash-lite | 1ª rodada no Gemini (+ repasse da assinatura de raciocínio) | 1 | 93,3% | 93,3% | 0 | `20261101-1520_*` |
| 7 | gemini-3.5-flash-lite | descrição do `comparativo` avisa que os totais excluem intraorçamentárias | 1 | **100%** | **100%** | 0 | `20261101-1527_*` |
| 8 | qwen2.5:7b | mesma API da rodada 7 (checagem de regressão) | 1 | 96,7% | 93,3% | 0 | `20261101-1528_*` |

¹ Antes do versionamento de prompt, o JSON não registra a versão. O texto usado é o que hoje é o `v2`.

### O que cada rodada ensinou

- **1 → 2:** a busca por nome de credor e as descrições "órgão × credor" resolveram a Caixa, e
  o 404 para outro ano resolveu a recusa de 2022. Mas expor `ano` como parâmetro fez o modelo
  **chamar ano=2022 sozinho** depois de já ter o dado certo, e recusar 4 perguntas de receita.
  Também passou a recusar perguntas de 2023 **sem chamar nenhuma tool**.
- **3a × 3b:** o prompt não era a causa (v1 ≈ v2). Com temperatura 0, as rodadas são praticamente
  idênticas: o erro é sistemático, não é ruído.
- **4:** tirar `ano` das tools (a API continua aceitando o parâmetro, só fora do OpenAPI)
  recuperou tudo e manteve os ganhos. Sobrou um erro: pra "quanto a Saúde gastou **em 2022**", o
  modelo responde o valor de 2023, ignorando `anos_dos_dados`. O detector de números **não** pega
  esse caso, porque o valor existe.
- **5:** guardrail em código (`aplicar_guardrail_ano`). Se a pergunta cita um ano ausente dos
  `anos_dos_dados` devolvidos pelas tools, a resposta vira "Não tenho esse dado". O relatório
  separa o acerto com e sem guardrail.

- **6:** o Gemini errou 2 totais por usar `comparativo_receita_despesa`, que por padrão exclui
  operações intraorçamentárias e devolve valores menores. O número existia na API (0 sem
  suporte), mas o significado era outro, e a descrição da tool não avisava disso. Não foi
  alucinação: foi ambiguidade da API.
- **7:** a descrição passou a dizer "NÃO use para totais", e a resposta ganhou o campo
  `observacao`. O Gemini foi a 100% sem precisar do guardrail, e recusou 2022 sozinho.
- **8:** a mesma mudança custou 1 caso no qwen. Ele voltou a pedir "qual órgão?" em vez de
  consultar o total de março, e o erro acontece no primeiro turno, antes de qualquer tool. A
  decisão foi **aceitar o trade-off**: o Gemini é o modelo do app online, e seguir ajustando
  descrições contra os mesmos 30 casos seria otimizar para a prova.
- Em `20261101-1512_*` houve um HTTP 503 de sobrecarga do `gemini-3.8-flash`. O arquivo foi
  descartado por ser falha do provedor, não avaliação. Por isso o modelo usado é o Flash-Lite.

### Subfunção e tipo de gasto (35 casos, 2026-11-18)

Origem: a pergunta real "qual foi o gasto em publicidade" (13/11) fez o agente rodar 6 rodadas em
círculo e desistir no limite, porque a API não tinha esse recorte. Entraram os endpoints
`despesas_subfuncoes` e `despesas_tipos_de_gasto` e **5 casos novos** (publicidade, combustível,
atenção básica, comunicação social e a maior subfunção da saúde). Daqui pra frente as rodadas têm
35 casos; as colunas "30 orig." e "5 novos" permitem comparar com as anteriores.

| # | Modelo | Mudança | Prompt | Acerto | Sem guardrail | 30 orig. | 5 novos | Sem suporte | Arquivo |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| 9 | gemini-3.5-flash-lite | endpoints novos | v1 | 97,1% | 97,1% | 30 | 4 | 0 | `20261118-1557_*` |
| 10 | gemini-3.5-flash-lite | + busca tolerante a plural | v3 | 100% | 100% | 30 | 5 | 0 | `20261118-1611_*` |
| 11 | qwen2.5-7b-8k | mesma API da rodada 10 | v1 | **100%** | 97,1% | 30 | 5 | 0 | `20261118-1617_*` |
| 12 | qwen2.5-7b-8k | mesma API da rodada 10 | v3 | 94,3% | 91,4% | 28 | 5 | 0 | `20261118-1618_*` |
| 13 | gemini-3.5-flash-lite | mesma API da rodada 10 (**configuração do app**) | v1 | **97,1%** | 97,1% | 29 | 5 | 0 | `20261118-1631_*` |

Todas com 1 repetição.

- **9:** o único erro foi um **bug da API achado pelo eval**: o agente buscou "combustivel" e a
  busca só casava com "TICKET COMBUSTÍVEL", porque os outros itens se chamam "COMBUSTÍVEIS"
  (o plural troca "el" por "eis"). A busca passou a usar o radical de cada palavra (teste
  `test_busca_aceita_plural_e_varias_palavras`).
- **10 × 9 não é um A/B do prompt:** entre as duas, a API mudou. A comparação limpa é 11 × 12.
- **11 × 12:** na mesma API, o prompt v3 (ferramentas novas descritas + "pare depois de duas
  tentativas") **piorou** o qwen: ele desistiu da Educação e da Caixa depois de UMA chamada
  malformada. O padrão continua `v1`; o v3 fica no código como experimento registrado.
- **qwen com janela de 8k:** com 12 ferramentas o prompt passou de ~2.900 para ~4.400 tokens, e
  o Ollama cortava o começo da conversa (`truncating input prompt limit=2050 prompt=4387` no
  `server.log`). O qwen perdia o resultado das tools e repetia `despesas_orgaos` até o limite.
  A rodada com o modelo cortado foi interrompida e descartada (falha de infraestrutura, não
  avaliação). Correção: [`deploy/ollama/Modelfile`](../deploy/ollama/Modelfile) com `num_ctx 8192`.
- **13:** o erro foi `desp_orgao_educacao_pago`. O Gemini chamou `despesas_orgaos` com `limite: 1`
  (só o maior órgão) e desistiu. O mesmo caso passou na rodada 9, então é variação do modelo, mas
  aponta uma fraqueza real: `despesas_orgaos` não filtra por órgão. Próximo passo registrado.
- **Números derivados:** desde esta versão o relatório guarda `numeros_derivados` (conta certa
  feita sobre números da API, ex. um percentual). É informativo: `numeros_sem_suporte` e o
  acerto continuam estritos, como nas rodadas antigas.

### Documentos da LOA 2023 (39 casos, 2026-12-12)

Origem: a S2 deu ao agente a ferramenta `documentos_busca` (busca híbrida no texto da LOA 2023,
com citação de página) e o prompt **v4** (= v1 + uma regra sobre quando consultar documentos).
Entraram **4 casos `doc_`** no fim do `casos.yaml`. As colunas "35 orig." e "4 doc_" permitem
comparar com as rodadas anteriores.

| # | Modelo | Mudança | Prompt | Acerto | Sem guardrail | 35 orig. | 4 doc_ | Sem suporte | Arquivo |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| 14 | gemini-3.5-flash-lite | 13ª tool `documentos_busca` (**configuração do app**) | v1 | 97,4% | 97,4% | **35** | 3 | 0 | `20261212-1610_*` |
| 15 | gemini-3.5-flash-lite | mesma API da rodada 14 | v4 | 97,4% | 97,4% | **35** | 3 | 0 | `20261212-1614_*` |
| 16 | qwen2.5-7b-8k | mesma API da rodada 14 | v1 | 87,2% | 84,6% | 32 | 2 | 1¹ | `20261212-1617_*` |
| 17 | qwen2.5-7b-8k | mesma API da rodada 14 | v4 | 92,3% | 89,7% | 33 | 3 | 1¹ | `20261212-1619_*` |

Todas com 1 repetição. ¹ Falso positivo: o "número" sem suporte é `19.006`, o número da lei
(Lei 19.006/2022), não um valor inventado.

- **14 × 15 (A/B limpo do prompt no Gemini):** os mesmos 38 acertos, com as mesmas tools. Quem
  resolve os `doc_` é a descrição da `documentos_busca`, não a regra do v4. **O padrão continua
  `v1`**: o critério era "não regredir nos 35 e ganhar nos `doc_`", e no modelo do app o v4 não ganhou.
- **`doc_despesa_fixada` falhou nos 4 runs:** a busca não traz o Art. 2º (p. 13) no top-5 para
  "despesa total fixada". É problema de recuperação (reranking/peso), não de prompt. Próximo passo registrado.
- **16 × 17:** no qwen o v4 ganhou 1 caso nos originais e 1 nos `doc_`, mas não foi limpo: consertou
  `desp_total_empenhado` e `desp_mes_marco` e passou a errar `rec_previsto` (chamou `metadados`;
  provável ambiguidade da regra do v4 com "previsto"). Com 1 repetição, é ruído.
- **Queda do qwen (rodada 11: 100% → rodada 16: 32/35):** a hipótese de estouro da janela de 8k foi
  **descartada** pelo `server.log` do Ollama: `n_ctx_slot = 8192` e `truncated = 0` em todas as
  148 requisições; o 1º turno usou ~3.950 tokens (v1) e ~4.060 (v4), com pico de 7.452 num caso `doc_`.
  Os dois erros com `tools=[]` foram o qwen respondendo "não tenho esse dado" no 1º turno em vez de
  chamar a tool, o mesmo padrão da rodada 8: um modelo 7B fica na fronteira de decisão quando as
  descrições de tool mudam. Como o app usa o Gemini, o trade-off é aceito, como na rodada 8.
- **`desp_educacao_dezembro`** (qwen, v1 e v4): `despesas_orgaos` com `limite: 1`, a mesma fraqueza
  da rodada 13 (`despesas_orgaos` não filtra por órgão).

### Rodadas 18-21: só os 4 `doc_`, 3 repetições

Ingestão nova (sem cabeçalho/rodapé repetido de página) e prompt v1. Comando:
`docker compose run --rm evals python evals/rodar.py --so <ids doc_> --repeticoes 3`.

**Mudança de critério entre 19 e 20:** um esperado com forma de citação (`"LOA 2023, p. 20"`)
passou a ser checado por documento e por página exata, cada um separado. Antes era substring da
resposta inteira, o que aceitava "p. 200" para "p. 20" e reprovava respostas que citavam o
documento e a página com outra redação. O verificador também passou a ignorar número de norma
(Lei 19.006/2022, Lei nº 4.320/64...). Por isso 18-19 e 20-21 não são comparáveis direto.

| # | Modelo | Critério de citação | Acerto (média x3) | Sem suporte | Arquivo |
|---|---|---|---:|---:|---|
| 18 | gemini-3.5-flash-lite | antigo (substring) | 83,3% | — | `20261213-0407_*` |
| 19 | qwen2.5-7b-8k | antigo (substring) | 50% | — | `20261213-0415_*` |
| 20 | gemini-3.5-flash-lite | **novo** (documento + página exata) | **100%** (100 / 100 / 100) | 0,3² | `20261214-2111_*` |
| 21 | qwen2.5-7b-8k | **novo** (documento + página exata) | 50% (50 / 50 / 50) | 0 | `20261214-2113_*` |
| 22 | gemini-3.5-flash-lite | novo; checagem pós-fix do guardrail (x1) | 100% | 0 | `20261214-2151_*` |

² Na 3ª repetição, `doc_creditos_suplementares` teve `4.320` e `18.955` marcados sem suporte.
Eram números de lei que o filtro de norma não pegou ("Leis Federais nº 4.320/1964 e nº 18.955/2022":
plural e lista). Falso positivo confirmado e corrigido no verificador depois da rodada 20.

- **Gemini:** `doc_creditos_suplementares` passou de 1/3 (18) para 3/3 (20). A reavaliação offline
  das respostas da 18 com o critério novo já dava 3/3: a diferença é critério, não modelo.
- **qwen, os mesmos 2 casos falham nas 3 repetições:** `doc_creditos_suplementares` (responde sem a
  página) e `doc_despesa_fixada` (responde R$ 5.972.514.000, a despesa só do Tesouro, tirada do
  TOTAL da tabela "Evolução da despesa do Tesouro"; o total geral é R$ 7.259.000.000). É limitação
  do 7B, não da ingestão: o número estava no trecho recuperado, só era o total errado.
- **22 (checagem, 1 repetição):** depois de `/documentos/busca` passar a devolver `anos_dos_dados` (o
  guardrail de ano agora cobre pergunta só de documentos). 4/4, guardrail acionado 0 vezes: o campo novo
  não mudou o comportamento do agente nem disparou o guardrail em pergunta sobre a LOA 2023.

### Limites destes números

- As rodadas 6 a 17 têm **uma repetição só**. O Gemini varia entre rodadas (o caso da Educação
  passou na 9 e falhou na 13 com a mesma API). As 3 repetições seguem pendentes: no plano
  gratuito, cada rodada de 35 casos levou de 11 minutos a mais de 1 hora por causa do limite
  de requisições por minuto.
- 30 casos escritos pelo próprio autor. O guardrail foi criado **depois** de ver o caso de 2022
  falhar, então esse caso não mede generalização. Casos novos devem vir do loop de feedback
  (`python -m orcamento.feedback`).
- Um modelo e uma máquina. Comparar com outro modelo, como o Groq `llama-3.3-70b-versatile`,
  exige só trocar o `.env`.

## LLM-as-a-Judge (S3, 20/12/2026)

Os casos de documento acima são conferidos por regra (número no gabarito SQL, citação por documento e
página). Isso não mede se uma resposta em texto é **fiel aos trechos** nem se está **correta e completa**
quando a redação muda. Para isso entrou um juiz LLM, e o juiz só vale o que a calibração contra rótulos
humanos mostrar.

**Como funciona**

- Conjunto: [`rag_juiz.yaml`](rag_juiz.yaml), 20 perguntas sobre a LOA 2023 (artigos da lei e anexos de
  vinculação e renúncia) + **4 pegadinhas** cuja resposta não está nos documentos (servidores, aeroporto,
  LOA 2024, inflação realizada). Cada caso tem referência, pontos obrigatórios e página. As referências
  foram conferidas pelo Claude contra o PDF (número e página na página citada; a tabela da p. 105 pela
  imagem; as pegadinhas por busca no PDF inteiro).
- Juiz: [`src/orcamento/juiz.py`](../src/orcamento/juiz.py) + prompt versionado
  [`juiz_v1`](../src/orcamento/prompts/juiz_v1.md). Três critérios **binários**: `fiel` (tudo que a resposta
  afirma está nos trechos), `correta` (bate com a referência no essencial), `completa` (cobre os pontos
  obrigatórios). Temperatura 0, saída JSON validada; JSON inválido ou veredito incoerente vira erro, nunca
  "passou".
- Modelo do juiz: **`openai/gpt-oss-120b` no Groq**, de outro fornecedor que o agente (Gemini) para
  evitar autopreferência. O plano era `llama-3.3-70b-versatile`, mas ele saiu do catálogo do Groq
  (404 em 20/12). Na rodada abaixo o modelo foi passado por `JUIZ_MODEL`; desde `9c4c86c` é o padrão.
- Rodar: `docker compose run --rm -e JUIZ_MODEL=openai/gpt-oss-120b evals python evals/rodar_juiz.py --pausa 3`
  e depois `python -m orcamento.calibracao csv|medir ...` ([`calibracao.py`](../src/orcamento/calibracao.py)).

**Rodada (1 repetição, agente `gemini-3.5-flash-lite` prompt v1)** — `20261220-0413_juiz_*`

| | Casos | Julgados | Erro do juiz | fiel | correta | completa |
|---|---:|---:|---:|---:|---:|---:|
| Juiz sobre os julgados | 24 | 21 | 3 | 14/21 | 14/21 | 12/21 |

Os 3 erros (`juiz_saude_tesouro`, `juiz_excecoes_limite`, `juiz_operacoes_credito_autorizacao`) são
**413 do Groq**: o plano gratuito aceita 8.000 tokens por minuto e esses prompts passaram disso (o agente
buscou 2 ou 3 vezes e os trechos vieram repetidos). Ficaram sem veredito, não contam como acerto.

**Rejulgamento dos 3 (`20261220-0442_juiz_*`)**, depois de tirar trechos duplicados em `extrair_trechos` e
trocar o padrão do juiz para `gpt-oss-120b` (`9c4c86c`). O agente roda de novo, então as respostas não são
as mesmas da rodada acima. `juiz_saude_tesouro` (fiel ✓, correta ✗, completa ✗) e `juiz_excecoes_limite`
(✗ ✗ ✗) foram julgados. `juiz_operacoes_credito_autorizacao` continua com 413: o agente fez várias buscas
com trechos **diferentes** (10.194 tokens), e deduplicar não basta. Caber exigiria cortar o tamanho dos
trechos no prompt do juiz, o que muda o que ele vê; fica como limite registrado.

**Calibração juiz × humano**

O Davi rotulou **12 casos** às cegas (CSV sem o veredito do juiz). Amostra por regra fixa, antes de olhar
vereditos: casos normais em posição ímpar no arquivo, sem os 3 com erro do juiz, + as 4 pegadinhas.
Depois da primeira passada, o Claude apontou 4 rótulos que contradiziam a regra escrita (ex.: recusa sem
número marcada como `fiel = n`; pegadinha respondida certo marcada como `correta = n`), sem dar a própria
opinião sobre o conteúdo; o Davi corrigiu os 4. Rótulos finais em `20261220-0413_rotulos_davi.csv`;
concordância em `..._calibracao.json`.

| Critério | n | Acordo | Kappa de Cohen |
|---|---:|---:|---:|
| `correta` | 12 | **100%** | **1,00** |
| `completa` | 12 | **100%** | **1,00** |
| `fiel` | 12 | 75% | 0,00 |

- **`fiel`: as 3 discordâncias são o mesmo padrão: o agente respondeu "não tenho esse dado".** A regra
  humana foi "recusa não inventa nada, então é fiel"; o juiz tratou "a informação não existe" como afirmação
  que precisa de apoio. Em 2 casos o dado **estava** nos trechos (`juiz_tesouro_vs_outras`: R$ 5.972.514.000 e
  R$ 1.286.486.000; `juiz_creditos_especiais_2022`: o Art. 9º); no 3º (`juiz_minimo_educacao`) a busca não
  trouxe o valor e o juiz reprovou porque "os trechos não confirmam a ausência". É **ambiguidade da
  rubrica**, não ruído do juiz: o `juiz_v1` não diz como tratar recusa. Próximo passo: `juiz_v2` com essa
  regra escrita, medido de novo.
- **Kappa 0,00 em `fiel` não quer dizer "concordância ao acaso" aqui:** o humano marcou `s` nos 12, e sem
  variação de um dos lados o kappa não tem o que medir. O número honesto para esse critério é o acordo
  (75%) mais a explicação acima.
- **Achado sobre o agente:** dos 12 casos rotulados, o agente recusou 4 perguntas que tinham resposta na
  LOA. Em 2 o dado estava nos trechos e ele não usou (recusa indevida); em 2 a busca não trouxe a página
  certa (`juiz_maior_funcao_tesouro`, p. 15; `juiz_minimo_educacao`, p. 107). Nenhum dos 12 inventou número.
  O erro do agente nos documentos é **recusar demais**, não alucinar.

**Limites**

- n = 12 na calibração e 1 repetição na rodada: intervalo largo, serve para achar padrão, não para cravar
  taxa. Kappa 1,00 em 12 casos é sinal bom, não prova.
- Um rotulador só (sem concordância entre humanos) e referências escritas pelo Claude.
- O juiz não roda no app; é avaliação offline.
