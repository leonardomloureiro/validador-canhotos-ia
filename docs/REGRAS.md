# Regras de aprovação do canhoto

Definidas pelo dono do processo. Implementadas em `src/regras.py`; cada regra tem
casos de teste em `testes/test_regras.py` baseados em ocorrências reais (com dados fictícios
na vitrine).

> **Mudar regra = mudar `regras.py` + um caso de teste novo.** Regra de aprovação é decisão
> de negócio: não muda sem autorização do dono do processo.

---

## O princípio

**O agente lê, o código confere.** O agente de IA só transcreve o documento (tipo, números
de NF, de CT-e, chaves, motorista, placas) e **nunca recebe a NF esperada**. A comparação é
feita por código, com igualdade exata. Nenhuma aprovação depende de o modelo "achar" que bate.

**O robô nunca recusa.** As saídas são APROVAR ou HUMANO. Recusar errado atrasa o pagamento
do motorista; deixar para o humano só custa o tempo que já se gasta hoje.

---

## Antes de ler qualquer documento (sem gastar Gemini)

| Situação na tela do portal | Decisão | Código |
|---|---|---|
| Nenhuma NF-e na tabela | HUMANO | `TELA_SEM_NF` |
| Nenhum documento visível (nem foto nem PDF) | HUMANO | `SEM_ARQUIVO` |

Várias NF na mesma ocorrência seguem para a leitura e são decididas pela regra 1b.

---

## Regra 1 — a NF está no documento → APROVAR (`NF_NO_DOCUMENTO`)

Se o **número** da NF da tela aparece em **qualquer** documento lido (NF-e, canhoto, ticket),
aprova direto, sem TMS.

- **Só o número precisa bater; a série não.** A tela mostra `2-59521`; o ticket do Cliente Alfa dizia
  "Nota Fiscal 59521, Série 0" → aprova.
- **Zeros à esquerda não contam:** `000038120` = `38120`.
- **Número e série grudados contam separados** (decisão do dono do processo): `004/226558`
  → 226558 (caso 710877, que a equipe aprovou e o robô tinha mandado para o humano);
  `000017543-010` → 17543; `5317/1` → 5317. Barra e hífen separam; ponto é milhar
  (`38.351` = 38351). Parte de um dígito só (a série "4", "1") é ignorada.
- **A NF também vale se vier da chave de 44 dígitos** (posições 26–34), mas **só se o dígito
  verificador conferir**. Chave com DV errado quer dizer que a IA trocou algum número — ela
  não aprova nada e fica registrada no dossiê como "chave lida com erro".
- **Basta um documento.** Se o arquivo tem três canhotos e um deles traz a NF, aprova.
- Os arquivos da ocorrência são lidos em ordem e a leitura **para** no primeiro que trouxer a
  NF (economiza Gemini).
- **Segunda leitura (autorizada pelo dono do processo):** se o agente leu alguma NF, mas
  nenhuma é a da tela, cada arquivo que trouxe NF é lido **uma vez mais** antes de ir para o
  humano. Caso que motivou: a foto da 710762 (NF 47758) saiu certa três vezes e, na quarta,
  como "3047758". Não abre porta para aprovação falsa: o agente não sabe a NF esperada. As
  duas leituras ficam no dossiê (`ia_<arquivo>.json` e `ia_<arquivo>_releitura.json`).

## Regra 1b — várias NF na tela → todas precisam estar nos documentos (`TODAS_NF_NO_DOCUMENTO`)

Decisão do dono do processo. Quando a tela do portal mostra **2 ou mais NF** na mesma
ocorrência, o robô **aprova só se TODAS aparecerem nos documentos**, cada uma do mesmo jeito da
regra 1 (número lido, com série separada, ou chave com dígito verificador válido). Faltou uma →
humano (`VARIAS_NF_FALTA_ALGUMA`), com o motivo dizendo qual faltou. **Não há caminho pelo TMS**
para várias NF. A leitura só para cedo (e a segunda leitura só é dispensada) quando todas já
foram achadas. Casos que motivaram: 711498 (523615 e 523614) e 711504 (523709 e 523708), do Cliente Delta.

## Regra 2 — CT-e → conferir no TMS (`CTE_CONFERIDO_NO_TMS`)

O CT-e normalmente não traz a NF. Se o agente leu um número de CT-e (ou uma chave de CT-e,
modelo 57, com DV válido):

1. TMS → menu de viagens → consulta de viagens → **Nº da nota = NF da tela** → data inicial
   01/01 do ano anterior → Filtrar.
2. **APROVAR** só se a **mesma linha** da tabela tiver, ao mesmo tempo:
   - a coluna **Conhecimento** (`numConhec`) igual ao CT-e lido;
   - o **motorista** igual ao do documento;
   - a **placa** igual a uma das placas do documento.

   Motorista e placa podem vir do próprio CT-e ou de outro documento da mesma ocorrência
   (um ticket, por exemplo).

**Por que motorista e placa (decisão do dono do processo):** o número do CT-e **se
repete** entre filiais e séries da transportadora. Na ocorrência **710865** (NF 38673), o motorista
mandou o DACTE **852307 série 3** de outra viagem (out/2026, Cliente Lambda → Cliente Mi,
motorista Daniel Moreira, placa FIC2E60). O TMS, para a NF 38673, mostrava **outro** CT-e
852307, de jan/2026, com o motorista Maurício e a placa FIC8H09. Pela regra antiga, só o
número, o robô aprovaria. Pela regra nova, vai para o humano.

**Consequência:** CT-e cujo documento não mostra motorista **e** placa não tem como ser
conferido → vai para o humano (`CTE_SEM_MOTORISTA_PLACA`), sem nem consultar o TMS.
Quando o número do CT-e bate mas motorista/placa não, o motivo avisa: "é outro CT-e com o
mesmo número, ou o documento é de outra viagem".

## Regra 3 — ticket sem a NF → conferir no TMS (`MOTORISTA_PLACA_NO_TMS`)

Se o documento é um TICKET, não trouxe a NF, mas tem **motorista e pelo menos uma placa**:

1. A mesma consulta da regra 2 (pela NF da tela).
2. Se **uma mesma linha** da tabela tem o **motorista** batendo **e** a **placa** (coluna
   Veículo) entre as placas do ticket → **APROVAR**.

Como o motorista é comparado: todas as palavras do nome mais curto precisam aparecer no mais
longo, na mesma ordem, com pelo menos duas palavras ("PEDRO HENRIQUE" bate com "PEDRO
HENRIQUE DOS REIS"; "PEDRO" sozinho não bate com nada). Acento, "DA/DE/DOS" e maiúsculas
não contam.

Como a placa é comparada: basta **uma** das placas do ticket (cavalo ou carreta). Placa antiga
e Mercosul são a mesma (`ABC1234` = `ABC1C34`), porque o TMS e o ticket nem sempre usam o
mesmo formato.

Motorista de uma linha e placa de outra **não** aprova.

**Ticket que mostra OUTRA NF também vai para o TMS (decisão do dono do processo).** Se
motorista e placa do ticket baterem na mesma linha do TMS (consultada pela NF da tela), aprova.
Histórico: antes essa situação ia para o humano (caso 711085); depois o dono do processo confirmou
que a **711801** — ticket do Cliente Gama com a NF 28336, tela com a NF 96401, motorista Rafael
Nunes e placa FIC9J24 batendo numa viagem de 06/10 — **estava certa**: "apesar da NF ser
diferente no documento, ao jogar no TMS e passar motorista e placa, está certo". A equipe também
tinha aprovado a 711085. As ocorrências que tinham ido para o humano só por essa regra foram
reabertas (711338, 711579, 711628, 711631, 711650, 711764, 711777).

**Ticket sem NF lida é relido antes do TMS** (mesma segunda leitura da regra 1): ticket
quase sempre traz a NF; se a segunda leitura achar a da tela, aprova pela regra 1; se achar
outra, vai para o humano.

**O código descarta "NF" que é peso ou valor:** trecho com PESO, VALOR, VLR, QTD,
QUANTIDADE ou TOTAL, ou número com vírgula decimal ("Peso NF 39.140" na 710782, "Peso Nfes
49.960,000" na 711081) não conta como NF.

Tolerâncias de nome e placa:
- a **última palavra** do nome pode estar cortada pela impressora ("ANDERSON LUIZ VALA" =
  "VALADARES"), se duas palavras inteiras já bateram;
- a placa pode vir com a **UF grudada** ("FIC1E83/PR") e com **O/I no lugar de 0/1** nas
  posições que são sempre número ("FICOC12" = FIC0C12);
- **não** se tolera número parecido no lugar da letra Mercosul ("FIC9100" ≠ "FIC9I00"): isso
  chegou a ser feito e foi desfeito no mesmo dia, porque aprovaria a 711085 errada.

## Regra 4 — tudo o mais → HUMANO

| Código | Quando |
|---|---|
| `NF_DIVERGENTE` | o documento traz NF, mas é outra. O motivo diz qual foi lida. |
| `TICKET_INCOMPLETO` | ticket sem NF e sem motorista + placa legíveis |
| `CTE_SEM_MOTORISTA_PLACA` | CT-e lido, mas nenhum documento mostra motorista e placa para conferir no TMS |
| `NF_NAO_ENCONTRADA` | nenhum número de NF ou CT-e legível |
| `NADA_LIDO` | o agente não reconheceu documento nenhum |
| `TMS_SEM_VIAGEM` | a NF não aparece no TMS ("Consulta vazia") |
| `TMS_NAO_BATEU` | o TMS respondeu, mas nenhuma linha bateu CT-e ou motorista + placa |
| `TMS_TELA_INESPERADA` | o TMS abriu uma tela diferente da tabela |
| `ERRO_REPETIDO` | a mesma ocorrência falhou `MAX_TENTATIVAS` vezes (rede, site, n8n) |
| `APROVADA_MAS_NA_FILA` | o robô aprovou, mas a ocorrência continua na fila |

---

## Caso real para guardar: ocorrência 710516

A tela diz NF-e **1-114**. O canhoto e a DANFE dizem **"N. 100 SÉRIE 1"**, e a chave
`1526 1011 4447 7700 0161 5500 1000 0001 0018 7654 3210` confirma: dígito verificador válido,
série 001, número **000000100**. O CNPJ de dentro da chave bate com o da tela; o número não.

Resultado: **HUMANO, `NF_DIVERGENTE`**. É exatamente o caso em que um agente que recebesse
"o 114 está aí?" tenderia a dizer que sim. Está nos testes.
