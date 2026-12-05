# O que montar no n8n

São **dois workflows pequenos**. Nenhum deles tem agendamento, loop ou navegador: quem
comanda o ciclo é o Python (ver README §2). O n8n só **lê documentos** e **grava a planilha**.

| Workflow | Para quê | Obrigatório? |
|---|---|---|
| **CANHOTO - LEITOR IA** | recebe um arquivo, o Gemini lê, devolve JSON | **sim** |
| **CANHOTO - REGISTRO** | recebe o resumo do ciclo e grava no Google Sheets | não (a verdade fica no banco local) |

---

## 0. Antes: a credencial de segurança (Header Auth)

Os webhooks ficam na internet. Sem senha, qualquer pessoa que descobrir a URL manda arquivo
para o seu Gemini (e gasta a sua cota). A trava é um header com um segredo.

1. n8n → **Credentials → Add credential → Header Auth**.
2. **Name:** `X-Token`
3. **Value:** um texto longo e aleatório. Para gerar um no PowerShell:
   ```powershell
   [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
   ```
4. Salve com o nome `Token validador canhotos`.
5. Guarde o mesmo valor no **cofre de credenciais** (nunca no `.env` nem no código):
   `python src/cofre.py definir N8N_HEADER_VALOR`; no `.env`, só o nome: `N8N_HEADER_NOME=X-Token`.

---

## 1. Workflow CANHOTO - LEITOR IA

```
RECEBE ARQUIVO ──► TIPO DO ARQUIVO ──PDF────► LÊ PDF ─────┐
 (Webhook)          (Switch)        ─IMAGEM──► LÊ IMAGEM ──┼──► CONFERE FORMATO ──┐
                                    ─fallback─────────────┐│        (Code)        │
                                                          ││                      ├──► RESPONDE
                        (saída de erro dos dois LÊ) ──────┴┴──► MONTA ERRO ───────┘  (Respond to
                                                                  (Code)              Webhook)
```

⚠️ **Os nomes dos nós são contrato de código.** Os dois nós Code leem
`$('RECEBE ARQUIVO')` pelo nome. Renomear esse nó quebra os dois em silêncio.

### 1.1 `RECEBE ARQUIVO` — nó **Webhook**

| Campo | Valor |
|---|---|
| HTTP Method | `POST` |
| Path | `canhoto-leitor` |
| Authentication | `Header Auth` → credencial `Token validador canhotos` |
| Respond | **`Using 'Respond to Webhook' Node`** |

O Python manda um formulário (multipart) com três campos: `arquivo` (o arquivo),
`ocorrencia` e `arquivo_id` (textos). O n8n põe o arquivo em **binary → `arquivo`** e os
textos em **`body.ocorrencia`** / **`body.arquivo_id`**.

**Como conferir:** clique em *Listen for test event*, e no PC rode
`python validador.py --testar-n8n <uma foto de canhoto>` com `N8N_WEBHOOK_LEITOR` apontando
para a **Test URL**. No painel de saída do Webhook deve aparecer a aba *Binary* com um item
chamado `arquivo`. Se aparecer com outro nome (ex.: `arquivo0`), use esse nome nos nós
`LÊ PDF`, `LÊ IMAGEM` e no Switch. Não preencha a opção *Field Name for Binary Data* do
Webhook: com ela o n8n renomeia o arquivo para `<nome>0`.

**Dica:** depois que o arquivo chegar, clique no alfinete (*Pin data*) no painel de saída
do Webhook. Os próximos nós passam a ser testados com esse arquivo (*Test step*), sem
precisar rodar o Python de novo. Tire o alfinete antes do teste final (§1.8).

### 1.2 `TIPO DO ARQUIVO` — nó **Switch** (Mode: Rules)

| Saída | Condição |
|---|---|
| `PDF` | `{{ $binary.arquivo.mimeType }}` **String → contains** `pdf` |
| `IMAGEM` | `{{ $binary.arquivo.mimeType }}` **String → contains** `image` |
| Options → **Fallback Output** | `Extra Output` (vai para `MONTA ERRO`) |

`contains`, e não `equals`: o valor real é `application/pdf` e `image/jpeg`. Foi `equals` com
`"pdf"` que fez o Switch do bot de complementares não rotear nada (defeito D-01).

### 1.3 `LÊ PDF` e `LÊ IMAGEM` — nó **Google Gemini**

| Campo | `LÊ PDF` | `LÊ IMAGEM` |
|---|---|---|
| Resource | `Document` | `Image` |
| Operation | `Analyze Document` | `Analyze Image` |
| Model | o mesmo nos dois (ver abaixo) | idem |
| Text Input / Prompt | o texto de `agentes/leitor-canhoto.md` (do `===` até o fim) | o **mesmo** texto |
| Input Type | `Binary File(s)` (o padrão é `Image URL(s)` — troque) | idem |
| Input Data Field Name(s) | `arquivo` (o padrão é `data` — troque) | `arquivo` |
| Simplify Output | ligado (padrão) | ligado |
| Options | **não adicione nada** | idem |

⚠️ **Não adicione a opção `Length of Description (Max Tokens)`.** Sem ela, o Gemini usa o
limite dele. Se adicionar, ela já vem com **300**, que corta o JSON no meio — e nos modelos
Flash o "raciocínio" interno do modelo também gasta desse limite. Se isso acontecer, o
`CONFERE FORMATO` devolve `resposta cortada pelo limite de tokens`.

Este nó **não tem** opção de temperatura (conferido no código do n8n). O prompt rígido e a
conferência no Python compensam.

Aba **Settings** dos dois:

| Campo | Valor |
|---|---|
| On Error | **`Continue (using error output)`** → liga a saída de erro em `MONTA ERRO` |
| Retry On Fail | ligado · Max Tries `2` · Wait `3000` ms (o Gemini às vezes responde 429/503) |

**Modelo:** comece com o `gemini-3.5-flash-lite` **pago** e meça no modo sombra. Se errar
leitura de foto torta (o lite errou esse tipo de coisa no bot de complementares), troque
para o Flash. Ao trocar, mude também a constante `MODELO` em `CONFERE FORMATO`.
Custo: na avaliação de novembro/2026 a leitura ainda rodava no plano gratuito; o custo no plano pago ainda não foi medido.

⚠️ **Plano gratuito do Gemini:** os termos permitem ao Google usar o conteúdo enviado para
melhorar os produtos — e os canhotos têm nome, CPF e assinatura. Use chave de projeto com
faturamento ativo.

### 1.4 `CONFERE FORMATO` — nó **Code**

Mode `Run Once for All Items`. Cole o conteúdo de **`n8n/confere-formato.js`**.

Liga **`LÊ PDF` (saída de sucesso)** e **`LÊ IMAGEM` (saída de sucesso)** na entrada dele.
Duas conexões na mesma entrada fazem o nó rodar uma vez por ramo — aqui é seguro porque
cada execução tem **um** arquivo e só um ramo roda.

### 1.5 `MONTA ERRO` — nó **Code**

Mode `Run Once for All Items`. Cole o conteúdo de **`n8n/monta-erro.js`**.

Entradas: a saída **Fallback** do Switch e as **saídas de erro** de `LÊ PDF` e `LÊ IMAGEM`.

### 1.6 `RESPONDE` — nó **Respond to Webhook**

| Campo | Valor |
|---|---|
| Respond With | `First Incoming Item` |
| Response Code | `200` (o Python olha o campo `ok`, não o código) |

Entradas: `CONFERE FORMATO` e `MONTA ERRO`.

### 1.7 Ativar

1. **Settings do workflow → Save successful production executions: `Save`.** Sem isso,
   execuções que deram certo não ficam no histórico — e o dossiê aponta para o id delas.
2. **Ative** o workflow (chave no topo).
3. Copie a **Production URL** do `RECEBE ARQUIVO` para o `.env` (a URL não é segredo: sem o
   cabeçalho, o n8n responde 403):
   `N8N_WEBHOOK_LEITOR=https://<seu-n8n>/webhook/canhoto-leitor`

A *Test URL* (`/webhook-test/...`) só funciona enquanto o botão *Listen for test event*
está ligado. Em produção use sempre a *Production URL*.

**HTTP 504 no log do validador** = quem cortou a conversa foi o servidor web na frente do
n8n (proxy com limite de tempo, muitas vezes 60 s), não o Gemini. Acontece com PDF grande
somado ao Retry. Se aparecer com frequência, peça a quem administra o servidor do n8n
para aumentar o limite de tempo do proxy para 120 s.

### 1.8 Testar sem tocar em site nenhum

No PowerShell, **na raiz do projeto**:

```bash
.\iniciar_validador.bat --testar-n8n "C:\caminho\de\um\canhoto.jpg"
```

Dica: digite o comando até `--testar-n8n `, arraste o arquivo da foto para a janela do
PowerShell (ele cola o caminho) e dê Enter.

Com a **Test URL**, use o botão **Execute workflow** (embaixo, no meio do canvas), e não o
*Listen for test event* de dentro do Webhook: o de dentro do nó roda **só o Webhook**, e o
resto do fluxo (Gemini, RESPONDE) não executa.

Mostra exatamente o que o agente leu. Bom para ajustar o prompt com fotos reais antes de
ligar o robô.

---

## 2. Workflow CANHOTO - REGISTRO (opcional)

> **Pode ficar no mesmo workflow do leitor** : os três nós
> abaixo entram no mesmo canvas, como uma segunda "trilha" com o seu próprio Webhook. Um
> workflow pode ter vários gatilhos; cada Webhook tem a sua URL e roda só a trilha dele.
> Não precisa de Apps Script: o nó Google Sheets do n8n grava direto.

```
RECEBE RESUMO ──► SEPARA LINHAS ──► GRAVA NA PLANILHA
  (Webhook)        (Split Out)       (Google Sheets)
```

| Nó | Tipo | Configuração |
|---|---|---|
| `RECEBE RESUMO` | Webhook | POST · Path `canhoto-registro` · Header Auth (mesma credencial) · Respond: `Immediately` |
| `SEPARA LINHAS` | Split Out | Fields To Split Out: `body.linhas` · Include: `No Other Fields` |
| `GRAVA NA PLANILHA` | Google Sheets | Resource `Sheet Within Document` · Operation `Append Row` · Document: **CANHOTOS PENDENTES** (tudo numa planilha só; antes era uma planilha separada) · Sheet: `Log_Canhotos` · Mapping Column Mode: `Map Each Column Automatically` · Options → Cell Format: `Let n8n format` (se existir) |

**A aba `Log_Canhotos` começa vazia.** No primeiro envio o n8n escreve o cabeçalho sozinho,
com os nomes e a ordem de `COLUNAS_PLANILHA` (em `registro.py`). Se por algum motivo ele não
escrever, cole na linha 1, uma palavra por coluna:

```
quando | ciclo | modo | ocorrencia | nf | embarcador | cnpj | data_entrega | status | regra | motivo | lido_pelo_agente | tipos_documento | tentativas | arquivos | execucoes_n8n | dossie
```

**Cell Format = `Let n8n format`** grava o texto como veio. No outro modo o Google tenta
"adivinhar" o tipo, e uma NF como `1-12` (série 1, número 12) vira a data 01/12.

Ative, copie a Production URL para `N8N_WEBHOOK_REGISTRO` no `.env` e teste:

```bash
iniciar_validador.bat --testar-registro
```

Deve aparecer uma linha com status `TESTE` na aba. Pode apagar depois.

### Como ler a planilha

Cada ciclo acrescenta **uma linha por ocorrência que ele mexeu** (ocorrência que ficou para
o humano não é relida, então não se repete a cada 15 minutos).

| Coluna | O que mostra |
|---|---|
| `status` | `SOMBRA` = aprovaria · `APROVADA` = clicou · `HUMANO` = fila da assistente · `ERRO` = tenta de novo no próximo ciclo · `FORA_DA_FILA` = alguém resolveu à mão |
| `regra` / `motivo` | qual regra decidiu e por quê, em português (ex.: "NF 27491 encontrada no documento CANHOTO…") |
| `lido_pelo_agente` | **o que o agente respondeu**, por arquivo: tipo, NF, CT-e, chave já decodificada, motorista, placas |
| `execucoes_n8n` | número da execução no n8n (Executions) — abre a resposta crua do Gemini |
| `dossie` | pasta no PC com os arquivos, prints e JSONs daquela ocorrência |

Filtro `status = HUMANO` é a lista de trabalho da assistente.

O Python manda **um POST por ciclo** com todas as ocorrências que mexeu. Se esse workflow
estiver fora do ar, o robô só registra um aviso no log e segue.

⚠️ Não apague nem renomeie colunas dessa aba sem conferir o mapeamento: em outro fluxo da
equipe, uma coluna apagada quebrou o mapeamento sem erro visível.

---

## 3. O que NÃO vai para o n8n, e por quê

| Fica no Python | Motivo |
|---|---|
| Navegador (Portal de comprovantes e TMS) | o Chrome e as sessões estão no seu PC; o n8n roda num servidor Linux remoto |
| Decisão de aprovar | depende da tabela do TMS, que só o Python vê; e é código testável (`testes/`) |
| Estado (o que já foi lido/aprovado) | um lugar só, no banco local, com histórico |
| Agendamento | Agendador de Tarefas do Windows, como o `bot_pagamentos` |

Com esse desenho **não existe ngrok**: o Python chama o n8n (do PC para fora), e nunca o
contrário. Nenhuma porta do PC fica aberta para a internet.

---

## 3. Segunda leitura com o Gemini Flash

Na releitura (quando a NF lida não bate com a da tela), o Python manda `modelo=forte`. Nos nós
**LÊ PDF** e **LÊ IMAGEM**, o campo **Model** passa para **By ID** com a expressão:

```
{{ $('RECEBE ARQUIVO').first().json.body.modelo === 'forte' ? 'models/gemini-3.5-flash' : 'models/gemini-3.5-flash-lite' }}
```

Confira os IDs exatos: escolha o modelo em *From list* e troque para *By ID* — o n8n mostra o ID.
No **CONFERE FORMATO**, a constante `MODELO` lê o mesmo campo (ver `n8n/confere-formato.js`).
Sem a expressão, o campo é ignorado e a releitura usa o mesmo modelo (nada quebra).

## 4. Aba Pendentes_Robo — a lista de trabalho da analista

Na trilha do REGISTRO, um **segundo ramo** sai do `RECEBE RESUMO`:

```
RECEBE RESUMO ─┬─► SEPARA LINHAS ─────► GRAVA NA PLANILHA   (Log_Canhotos, Append)
               └─► SEPARA PENDÊNCIAS ─► GRAVA PENDÊNCIAS    (Pendentes_Robo, Append or Update)
```

| Nó | Tipo | Configuração |
|---|---|---|
| `SEPARA PENDÊNCIAS` | Split Out | Fields To Split Out `body.pendencias` · Include `No Other Fields` |
| `GRAVA PENDÊNCIAS` | Google Sheets | Operation **Append or Update Row** · aba `Pendentes_Robo` · Map Each Column Automatically · **Column to match on: `Ocorrência`** · Cell Format `Let n8n format` |

Cabeçalho da aba (linha 1):

```
Ocorrência,NF,Embarcador,CNPJ,Data entrega,Por que ficou com você,O que o robô leu,Documentos,Situação,Entrou na lista,Saiu da lista,Dossiê
```

A linha entra como **PENDENTE** quando o robô manda a ocorrência para o humano e vira
**RESOLVIDA (saiu da fila)** quando ela some da fila do portal por mais de 20 minutos.
Para carregar o que já está com a analista: botão **"Enviar pendências para a planilha"**.

## 5. Aba Painel + alerta

Terceiro ramo do `RECEBE RESUMO` — uma linha por rodada do pipeline:

```
RECEBE RESUMO ─┬─► SEPARA LINHAS ─────► GRAVA NA PLANILHA   (Log_Canhotos)
               ├─► SEPARA PENDÊNCIAS ─► GRAVA PENDÊNCIAS    (Pendentes_Robo)
               └─► SEPARA RODADAS ────► GRAVA PAINEL ─► DEU PROBLEMA? ─► AVISA
```

| Nó | Tipo | Configuração |
|---|---|---|
| `SEPARA RODADAS` | Split Out | Fields To Split Out `body.rodadas` · Include `No Other Fields` |
| `GRAVA PAINEL` | Google Sheets | Append Row · aba `Painel` · Map Each Column Automatically · Cell Format `Let n8n format` |
| `DEU PROBLEMA?` | If | `{{ $json["Situação"] }}` **is not equal to** `OK` |
| `AVISA` | Gmail → Send (saída *true* do If) | Para: o seu e-mail · Assunto `Pipeline de canhotos: rodada {{ $json["Rodada"] }} com problema` · Mensagem com `Validador`, `Pagamentos`, `Primeiro erro`, `Onde olhar` |

Cabeçalho da aba `Painel`:

```
Rodada,Início,Fim,Duração (min),Situação,Validador,Pagamentos,Conferência,Modo,Na fila,Lidas,Aprovadas,Aprovaria (sombra),Para o humano,Com erro (relê depois),Aguardando aprovação,Pagamentos tentados,Cruzamento,Primeiro erro,Onde olhar
```
