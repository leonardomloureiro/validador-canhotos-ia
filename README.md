# Pipeline de Canhotos — validação de comprovantes de entrega com IA + pagamento de frete (RPA)

Dois robôs em Python que tiram do trabalho manual o fechamento financeiro de uma viagem de carga:

1. **Validador de canhotos** — lê a fila de comprovantes de entrega de um portal, manda cada foto/PDF
   para um agente de IA (n8n + Gemini) **transcrever**, decide **por código** se o documento prova a
   entrega daquela nota fiscal (consultando o TMS quando precisa) e aprova no portal — ou deixa para
   uma pessoa, com o motivo escrito.
2. **Bot de pagamentos** — cruza os canhotos aprovados com o relatório de viagens e paga o saldo do
   frete no TMS, com travas para nunca pagar errado ou em dobro.

> **Em produção (nov/2026):** 74% dos comprovantes aprovados sem pessoa · 96% das viagens pagas ou
> resolvidas sem intervenção · 98,4% de sucesso no pagamento · aprovação 65% mais rápida (mediana de
> 6,3 h → 2,2 h) · ~170 h/mês de trabalho manual evitadas · 0 falsos positivos nas 49 aprovações conferidas no modo sombra ·
> 109 testes.
> Tema do meu Trabalho de Formatura na Poli-USP, em fase final ([ver abaixo](#trabalho-de-formatura)).

Um orquestrador (`pipeline.py`) roda os dois numa rodada só, com vigia de travamento, log central e um
painel com alerta por e-mail.

> **Vitrine de portfólio.** Versão anonimizada de um sistema em produção numa transportadora: nomes
> de empresas, pessoas, placas, notas e sistemas internos foram trocados por fictícios ou genéricos,
> e as falhas de segurança encontradas na revisão foram corrigidas (ver [SEGURANCA.md](SEGURANCA.md)).
> A lógica e as regras de negócio são as reais.

---

## O problema

Depois de cada entrega, o motorista envia o comprovante por um portal: canhoto da NF-e, ticket de
balança, DACTE, romaneio — foto torta, PDF de várias páginas, às vezes o documento de outra viagem.
Uma analista abria ocorrência por ocorrência, procurava o número da nota fiscal na imagem e, quando
o documento não trazia a nota (um CT-e, um ticket), ia ao TMS conferir motorista e placa da viagem.
Só depois disso o saldo do frete podia ser pago — outro passo manual, no TMS.

- Volume: cerca de **3 mil viagens por mês**, tocadas por uma equipe de 2 a 3 assistentes.
- Tempo manual por viagem: **4,2 min** em média (1,6 min para validar e 2,6 min para pagar),
  cronometrado em 30 execuções (IC 95%: 3,77 a 4,63 min). Dá cerca de **210 h de trabalho por mês**.
  São os parâmetros usados pela métrica de tempo poupado (`MIN_POR_VIAGEM`, `MIN_VALIDACAO`).
- Errar para o lado da aprovação paga uma viagem sem prova de entrega; errar para o lado da recusa
  atrasa o pagamento do motorista.

## A solução

```mermaid
flowchart LR
    subgraph PC["PC do operador (Windows)"]
        PIPE["pipeline.py<br/>orquestrador + vigia"]
        VAL["Validador<br/>Python + Selenium"]
        REG["regras.py<br/><b>decide</b>"]
        PAG["Bot de pagamentos<br/>Python + Selenium"]
        DB[("SQLite + dossiês<br/>dados/")]
        COFRE[["Cofre de credenciais"]]
    end
    subgraph N8N["n8n (self-hosted)"]
        WH["Webhook<br/>Header Auth"] --> GEM["Gemini<br/><b>lê</b>"] --> FMT["Confere formato"]
        WR["Webhook registro"] --> GS[("Google Sheets<br/>log · pendências · painel")]
    end
    PORTAL["Portal de<br/>comprovantes"]
    TMS["TMS"]
    BI["BI<br/>relatório de viagens"]
    API["Apps Script<br/>fila de pagamentos"]

    PIPE --> VAL & PAG
    VAL -- "fila, documentos, aprovar" --> PORTAL
    VAL -- "foto/PDF (HTTPS + token)" --> WH
    FMT -- "JSON transcrito" --> VAL
    VAL --> REG
    REG -- "CT-e / ticket: conferir viagem" --> TMS
    VAL --> DB
    VAL -- "resumo do ciclo" --> WR
    PAG -- "relatório de aprovados" --> PORTAL
    PAG -- "relatório (CSV)" --> BI
    PAG -- "fila (HTTPS + token)" --> API
    PAG -- "paga o saldo" --> TMS
    COFRE -.-> VAL & PAG
```

### Um ciclo do validador

```mermaid
sequenceDiagram
    participant V as Validador (Python)
    participant P as Portal
    participant N as n8n + Gemini
    participant R as regras.py
    participant T as TMS
    V->>P: lê a fila; abre cada ocorrência nova; baixa os documentos com a sessão
    par enquanto o navegador abre a próxima
        V->>N: POST arquivo (sem a NF esperada)
        N-->>V: {"documentos": [tipo, nfs+trecho, ctes, chaves, motorista, placas]}
    end
    V->>R: NF da tela + leituras
    alt NF no documento (ou chave com DV válido)
        R-->>V: APROVAR
    else CT-e ou ticket com motorista + placa
        R-->>V: precisa do TMS
        V->>T: consulta pela NF (só leitura)
        V->>R: linhas do TMS
        R-->>V: APROVAR se CT-e/motorista/placa batem na MESMA linha, senão HUMANO
    else qualquer outra coisa
        R-->>V: HUMANO, com o motivo
    end
    V->>P: reabre pelo número, refaz a decisão, confere NF e botão, aprova (modo ATIVO)
```

Diagramas C4 (contexto e containers): [docs/arquitetura/C4_1_Contexto.svg](docs/arquitetura/C4_1_Contexto.svg)
e [docs/arquitetura/C4_2_Containers.svg](docs/arquitetura/C4_2_Containers.svg) (gerados por
`ferramentas/gerar_c4.py`).

---

## Decisões de projeto

### 1. A IA lê, a regra decide
- O agente **só transcreve** (tipo do documento, números de NF e CT-e com o **trecho** de onde saíram,
  chaves de 44 dígitos, motorista, placas) e **nunca recebe a NF esperada**. Quem não sabe a resposta
  não tem como "confirmar" o que não viu — foi exatamente o que aconteceu num robô anterior, em que o
  agente recebia o valor esperado e o "encontrava" numa imagem que não o tinha.
- A decisão é **comparação exata em código** (`src/regras.py`), testada com casos que aconteceram.
  Toda aprovação tem uma linha de código responsável e uma evidência no dossiê.
- A chave de acesso só vale se o **dígito verificador** conferir — a única prova matemática de que a
  IA leu os 44 dígitos sem errar.
- Erros conhecidos do modelo viram regra: "Peso NF 39.140" não é nota; número e série grudados
  (`004/226558`) contam separados; placa antiga = Mercosul; nome cortado pela impressora do ticket é
  aceito só na última palavra e depois de duas palavras inteiras.
- **Segunda leitura** (com o modelo mais forte) quando a NF lida não bate — uma vez só, sem "pescar".
- O robô **nunca recusa**: o que não bate vai para a pessoa, com o motivo em português.

Detalhes e exemplos: [docs/REGRAS.md](docs/REGRAS.md) · prompt versionado: [agentes/leitor-canhoto.md](agentes/leitor-canhoto.md).

### 2. Python comanda, n8n só lê
O navegador precisa rodar no PC (sessões do portal e do TMS); o n8n roda num servidor. Com o Python
chamando o webhook (e não o contrário) **nenhuma porta do PC fica aberta para a internet**, o estado
fica num lugar só (SQLite) e o prompt continua editável no n8n, com histórico de cada leitura.

### 3. Rastreabilidade
Cada ocorrência tem um **dossiê** (`tela.json`, documentos com SHA-256, resposta completa da IA com o
id da execução no n8n, linhas do TMS, decisão, print antes do clique) e um **histórico de eventos**
no banco. `python src/validador.py --relatorio <ocorrência>` responde "por que o robô aprovou isso?"
em segundos. A equipe acompanha pela planilha (log, lista de pendências, painel por rodada).

### 4. Recuperação de falha
Coleta e leitura em paralelo; Gemini sobrecarregado → nova tentativa com espera crescente; navegador
morto ou internet fora → espera, reabre, reloga e repete a ação; etapa calada por 5 min → o pipeline
encerra e recomeça de onde parou; erro repetido → vai para a pessoa em vez de girar para sempre;
antes de cada clique a decisão é **refeita com as regras atuais**. No pagamento, depois que o botão
Pagar foi clicado, a NF **nunca** é repetida automaticamente.

### 5. Ligar com segurança
**Modo SOMBRA** (decide tudo, não clica) por dias, comparado com a equipe por uma planilha de
conferência; depois **ATIVO** com limite de aprovações por ciclo; o pagamento tem chave própria
(`PIPELINE_PAGAR`). Duas linhas no `.env` param tudo.

### 6. Segurança
Segredos no cofre de credenciais do sistema (nunca no `.env`), HTTPS sempre conferido (sem
`verify=False`, mesmo atrás de proxy corporativo), webhooks e API da planilha com token, dado pessoal
mascarado nos logs, travas atômicas e retenção de 90 dias para o que tem dado pessoal.
Lista completa, com o antes e o depois: [SEGURANCA.md](SEGURANCA.md).

---

## Resultado

Novembro de 2026, o primeiro mês com o pipeline completo. O robô de pagamentos roda desde 07/10/2026;
o validador passou a aprovar no portal em 05/11/2026, depois do modo sombra.

| Indicador | Resultado |
|---|---|
| Comprovantes analisados pelo validador | 2.839 |
| Aprovados pelo robô, sem pessoa | **73,9%** (2.099) |
| Viagens tratadas pelo robô de pagamentos | 2.740 |
| Concluídas sem intervenção humana (pagas, aguardando parcela ou sem nada a pagar) | **96,2%** |
| Sucesso do pagamento (sucessos ÷ sucessos + falhas do robô) | **98,4%** |
| Pagas na primeira tentativa | 96,8% |
| Chegada do comprovante → aprovação (mediana) | **6,3 h → 2,2 h (−65%)** |
| Aprovados em até 24 h | 72,9% → 83,4% |
| Aprovação → pagamento (mediana) | 1,1 h · 98,4% pagos em até 24 h |
| Trabalho manual evitado (estimado: volume × tempo cronometrado) | **~170 h no mês ≈ 1 pessoa em tempo integral** |
| Capacidade em 8 h ÷ demanda média de um dia útil | validador 7,7× · pagamentos 2,7× (o gargalo) |

A equipe que fazia o processo foi realocada para outras atividades; as exceções continuam com pessoas,
que recebem cada caso com o motivo escrito, o que o agente leu e as linhas do TMS.

**Modo sombra (04 e 05/11/2026, ~25 h).** O robô decidiu 114 ocorrências sem clicar. Nas 57 em que a
decisão da equipe é conhecida: **93% de concordância** (kappa de Cohen 0,63) e **nenhum falso positivo**
nas 49 aprovações conferidas. No período, o prompt foi da v2 à v4, entrou a segunda leitura e a regra do
CT-e passou a exigir motorista e placa na mesma linha do TMS.

**Onde ainda há trabalho manual.** Quase metade dos comprovantes não aprovados em novembro foi falha
técnica, principalmente o limite de requisições do plano gratuito do Gemini (cerca de 22% das decisões
foram novas tentativas). O plano pago é a principal alavanca para subir a taxa de automação.

**Limites desta avaliação:** um mês de operação; tempo poupado estimado; a comparação de lead time usa
seis dias com o robô contra fev–jul/2026 sem o robô; não houve auditoria amostral das aprovações no
modo ativo.

- **109 testes automatizados**, sem internet nem navegador.

## Trabalho de Formatura

Este sistema é o objeto do meu Trabalho de Formatura (em fase final) em Engenharia de Produção na Escola Politécnica da
USP (2026), orientado pelo Prof. Dr. Renan Favarão da Silva: *Automação de processos em serviços de
intermediação logística por meio de workflows digitais, robotic process automation e agentes de
inteligência artificial*. O trabalho usa Design Science Research em seis etapas (mapeamento AS IS,
requisitos, desenvolvimento, modo sombra, avaliação em operação e comunicação) e propõe 18 diretrizes
para automação de conferência documental com IA, resumidas no princípio **a IA lê, a regra decide**.

---

## Estrutura

```
├── src/
│   ├── validador.py          # o maestro do validador (etapas A–E, linha de comando)
│   ├── regras.py             # A DECISÃO — sem navegador, sem IA: dados entram, decisão sai
│   ├── leitor_ia.py          # ponte com o webhook do n8n (+ segunda leitura)
│   ├── portal.py · tms.py    # Selenium: portal de comprovantes e TMS (só leitura)
│   ├── registro.py           # SQLite, histórico, dossiê, planilha, retenção
│   ├── navegador.py          # base Selenium (espera, clique JS, evidência, Chrome órfão)
│   ├── seletores.py          # TODOS os seletores de tela (fictícios na vitrine)
│   ├── pipeline.py           # orquestrador: validador ‖ pagamentos, vigia, log central, painel
│   ├── bot_pagamentos.py     # paga o saldo no TMS
│   ├── cruzamento_dados.py   # aprovados do portal × relatório de viagens (NF + CT-e + embarcador)
│   ├── relatorio_viagens.py · portal_relatorio.py · rpa_base.py   # extração dos relatórios
│   ├── resumo_do_dia.py      # métrica de automação e tempo poupado
│   ├── conferir_com_equipe.py# planilha robô × equipe (modo sombra)
│   └── config.py · cofre.py · tls.py · mascarar.py · trava.py · planilha_api.py
├── testes/                   # 109 testes (regras, leitura, registro, recuperação, segurança)
├── agentes/leitor-canhoto.md # prompt do agente (fonte da verdade, versionado)
├── n8n/                      # código dos nós Code do workflow
├── apps-script/              # API da fila de pagamentos (Google Apps Script)
├── docs/                     # REGRAS.md · N8N.md · OPERACAO.md · arquitetura/ (C4)
├── ferramentas/gerar_c4.py   # gera os diagramas C4
├── iniciar_validador.bat · iniciar_pipeline.bat   # chamados pelo Agendador de Tarefas
├── .env.exemplo · requirements.txt · SEGURANCA.md
```

---

## Como instalar e configurar

Requisitos: Windows (o cofre e o agendador usados são os do Windows; o código roda em outros sistemas
com `keyring`), Google Chrome e Python 3.10+.

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.exemplo .env          # preencha URLs, usuários e o modo (nada secreto)
```

Segredos, no cofre de credenciais (pedem o valor sem mostrar na tela):

```bash
python src/cofre.py definir TMS_SENHA
python src/cofre.py definir PORTAL_SENHA
python src/cofre.py definir BI_SENHA
python src/cofre.py definir N8N_HEADER_VALOR
python src/cofre.py definir SHEET_API_URL
python src/cofre.py token-planilha        # gera o SHEET_API_TOKEN e copia para colar no Apps Script
python src/cofre.py listar                # confere (mostra só o tamanho)
```

- **n8n:** monte os workflows seguindo [docs/N8N.md](docs/N8N.md) (código dos nós em `n8n/`,
  prompt em `agentes/leitor-canhoto.md`).
- **Apps Script:** publique `apps-script/fila_pagamentos.gs` como app da Web e cadastre
  `API_TOKEN` e `ID_PLANILHA` nas propriedades do script.

## Como rodar

Do mais seguro ao ATIVO (nenhum dos quatro primeiros aprova nada):

```bash
python src/validador.py --testar-n8n caminho\canhoto.jpg     # só o n8n: o que o agente leu
python src/validador.py --parar-em coleta --limite 3          # login, fila, download
python src/validador.py --parar-em leitura --limite 5         # + leitura e decisão, sem TMS
python src/validador.py --modo sombra --limite 10             # ciclo inteiro, sem clicar
python src/pipeline.py                                        # rodada completa (MODO e PIPELINE_PAGAR do .env)
python src/validador.py --relatorio 710198                    # histórico de uma ocorrência
python src/resumo_do_dia.py --mes                             # métrica de automação
```

Agendamento, modo sombra, dossiê e o que acontece em cada falha: [docs/OPERACAO.md](docs/OPERACAO.md).

## Como rodar os testes

```bash
python -m unittest discover -s testes -v
```

109 testes, todos offline: as regras com casos que aconteceram de verdade (com dados fictícios), a
segunda leitura e o tratamento de instabilidade do Gemini (n8n simulado), o registro/dossiê, a
recuperação do navegador (navegador falso) e as correções de segurança (máscara, cofre, travas,
webhook, API da planilha, varredura contra `verify=False` & cia.).

---

## O que é simulado na vitrine

- **Sistemas:** o portal de comprovantes, o TMS e o painel de BI são produtos de terceiros/internos;
  aqui aparecem com nomes genéricos. URLs de exemplo usam o domínio reservado `.invalid`.
- **Seletores de tela:** todos os ids, classes, XPaths, CSS, data-attributes, textos de menu e funções
  JavaScript dos três sistemas são **fictícios** e ficam num lugar só, `src/seletores.py`; para usar,
  troque pelos da sua tela (a estrutura do fluxo e a lógica são as reais).
- **Dados:** clientes ("Cliente Alfa", "Transportadora Beta"…), motoristas, placas (`FIC…`), números de
  ocorrência, NF, CT-e e ids de arquivo são fictícios; o CNPJ é o de exemplo `11.222.333/0001-81`;
  as chaves de acesso foram montadas com dígito verificador válido. Cada teste verifica exatamente o
  que verificava com os dados originais.
- **Configuração de pagamento** (código da operação de cartão, tipo de favorecido, região do relatório)
  vem do `.env` em vez de estar no código.
- **Não roda sozinho:** sem portal, TMS, BI, n8n e Apps Script reais o robô não tem o que operar — os
  testes cobrem a lógica sem nenhum deles.
- **Números da operação:** vêm do Trabalho de Formatura, agregados e sem nenhum valor financeiro; a
  empresa e os sistemas não são identificados.


---

## Autor

**Leonardo Machado Loureiro** · Engenharia de Produção (Escola Politécnica da USP) · automação de processos,
RPA, agentes de IA e dados · [LinkedIn](https://www.linkedin.com/in/leonardomloureiro/)
