# Operação — como o robô roda, como se liga e como se investiga

Este documento é o manual de operação (adaptado para a vitrine). O porquê das escolhas está no
[README](../README.md); as regras de aprovação em [REGRAS.md](REGRAS.md); a montagem do n8n em
[N8N.md](N8N.md).

---

## 1. Como o Python conversa com o n8n

O Python **comanda**; o n8n só **lê documentos** e **grava a planilha**. É o mesmo padrão de uma
API comum: o Python faz um `POST` para o webhook, o n8n trabalha e **responde na mesma conexão**.

```python
requests.post(N8N_WEBHOOK_LEITOR, headers={"X-Token": "<do cofre>"},
              files={"arquivo": foto}, data={"ocorrencia": "710198", "arquivo_id": "..."})
# → {"ok": true, "leitura": {"documentos": [...]}, "execucao_n8n": "..."}
```

```
 PYTHON (PC do operador)                         N8N (servidor)
 ───────────────────────                         ──────────────
 1. abre o portal, baixa a foto
 2. POST /webhook/canhoto-leitor  ───────────►  3. Webhook (Header Auth) recebe
    (foto + nº da ocorrência)                     4. Switch: PDF ou imagem?
                                                  5. Gemini transcreve
       ... o Python espera ...                    6. CONFERE FORMATO valida o JSON
 8. recebe o JSON  ◄──────────────────────────── 7. Respond to Webhook
 9. regras.py decide: aprova / TMS / humano
```

**Por que não o contrário (n8n comandando e chamando o Python)?** O navegador precisa rodar no PC
(Chrome com as sessões do portal e do TMS) e o n8n roda num servidor remoto. Se o n8n comandasse,
teria de chamar o PC a cada passo — o que exige um túnel expondo uma porta do PC à internet, com
URL que muda e estado espalhado entre os dois. Invertendo:

| | n8n comanda | **Python comanda (este desenho)** |
|---|---|---|
| porta do PC aberta para a internet | precisa (túnel) | **não precisa** — o PC só faz chamadas para fora |
| quem decide | n8n, sem ver o TMS | **Python, que está logado no TMS** |
| onde fica o estado | espalhado | **num lugar só (SQLite local)** |
| onde fica o prompt | n8n | **n8n** (editável, com histórico de execuções) |

---

## 2. O ciclo, etapa por etapa

Cada site é visitado **uma vez por ciclo**, não uma vez por canhoto:

| Etapa | Onde | O que faz |
|---|---|---|
| **A. Coletar** | portal | entra (pula o login se a sessão do perfil ainda vale), lê a fila inteira e, para cada ocorrência **nova**, abre, lê a tabela (CNPJ, embarcador, NF) e baixa os documentos por HTTP **com a sessão** |
| **B. Ler** | n8n | assim que uma ocorrência termina de baixar, os arquivos vão para o n8n numa thread — **enquanto o navegador já abre a próxima** (até `IA_PARALELO` leituras ao mesmo tempo). Para no primeiro arquivo que trouxer a NF |
| **C. Decidir** | `regras.py` | NF no documento → aprova; CT-e ou ticket → TMS; o resto → humano |
| **D. TMS** | TMS | só para quem precisa. Um login, uma consulta por NF (duas ocorrências com a mesma NF = uma consulta) |
| **E. Aprovar** | portal | reabre cada ocorrência **pelo número**, refaz a decisão com as regras atuais, confere que a NF da tela é a julgada e que o botão aponta para ela, e clica. No modo **SOMBRA** só registra "aprovaria" |

Ocorrência que já ficou para o humano **não é lida de novo** (não gasta Gemini à toa). Ocorrência
com erro (rede, site, n8n) é tentada de novo até `MAX_TENTATIVAS` e depois vai para o humano.

---

## 3. Primeira execução — do mais seguro ao ATIVO

Cada passo só depois do anterior dar certo. Nenhum dos passos 1 a 5 aprova nada.

| # | Comando (na raiz do projeto) | O que confirma |
|---|---|---|
| 1 | `python src/validador.py --testar-n8n <foto de canhoto>` | o n8n recebe, o Gemini lê, o JSON volta. Repita com PDF e fotos difíceis |
| 1b | `python src/validador.py --testar-registro` | a planilha recebe uma linha `TESTE` |
| 2 | `python src/validador.py --parar-em coleta --limite 3` | login, fila, abertura e download. Abra os dossiês: os arquivos são os da tela? |
| 3 | `python src/validador.py --parar-em leitura --limite 5` | coleta + leitura + decisão (sem TMS) |
| 4 | `python src/validador.py --modo sombra --limite 10` | o ciclo inteiro, inclusive TMS, **sem clicar em aprovar** |
| 5 | **modo SOMBRA por 1 a 2 semanas** no agendador | ver §5 |
| 6 | `MODO=ATIVO` no `.env` (com `LIMITE_APROVACOES_POR_CICLO` baixo no início) | aprova de verdade |

Ordem de ligar o pipeline: `MODO=SOMBRA` + `PIPELINE_PAGAR=0` → testar o clique e passar a
`MODO=ATIVO` → por último `PIPELINE_PAGAR=1`.

**Para parar tudo na hora:** `MODO=SOMBRA` (para de aprovar) e/ou `PIPELINE_PAGAR=0` (para de pagar).
**Para conferir:** `python src/validador.py --checar-fila` (só lê a lista; diz se alguma APROVADA ficou na fila).

---

## 4. Agendamento (Agendador de Tarefas do Windows)

1. **Criar Tarefa** → "Executar somente quando o usuário estiver conectado" (o Chrome precisa de sessão).
2. **Disparador:** diário, repetir a cada 15 minutos durante o expediente.
3. **Ação:** `iniciar_pipeline.bat` (ou `iniciar_validador.bat` só para o validador), "Iniciar em" = raiz do projeto.
4. **Configurações:** "Se a tarefa já estiver em execução: Não iniciar uma nova instância".

Além disso, cada processo tem **trava própria** (`dados/validador.lock`, `dados/pipeline.lock`,
`dados/pagamentos.lock`, criadas de forma atômica): se o agendador disparar com uma rodada ainda
rodando, a segunda sai sem fazer nada. Trava órfã (processo morto) é removida sozinha.

---

## 5. Modo sombra — medir antes de ligar

No modo SOMBRA o robô decide tudo e grava `SOMBRA` (com "[aprovaria]" no motivo) ou `HUMANO`, mas
não clica. A equipe continua trabalhando normalmente; quando ela resolve uma ocorrência, ela sai
da fila e o robô marca `FORA_DA_FILA`, mantendo a regra e o motivo dele.

Para comparar: `python src/conferir_com_equipe.py <relatório de aprovados do portal>.xlsx` gera
`dados/conferencia_<dia>.xlsx` — decisão do robô × aprovação da equipe, uma linha por ocorrência.
O número que importa é **quantas o robô "aprovaria" e a equipe recusou** — precisa ser zero, ou
perto disso, antes do ATIVO. "Robô mandou para humano e a equipe aprovou" é só trabalho que
continua manual.

---

## 6. Rastreabilidade — "o que aconteceu com a ocorrência X?"

```bash
python src/validador.py --relatorio 710198
```

Mostra status, regra, motivo, NF, arquivos, onde está o dossiê e **o histórico completo**, evento
por evento. O dossiê fica em `dados/dossies/<data>/<ocorrência>/`:

| Arquivo | O que tem |
|---|---|
| `tela.json` + print | o que o portal mostrava: NF, CNPJ, embarcador, data de entrega, arquivos |
| `<id>.jpg` / `<id>.pdf` | os documentos baixados (SHA-256 no histórico) |
| `ia_<id>.json` | a resposta **completa** do agente: documentos, números, **trechos**, modelo, versão do prompt e **id da execução no n8n** |
| `decisao_previa.json` | quando precisou de TMS: o que ia procurar lá |
| `tms.json` + print | **todas** as linhas e colunas que o TMS mostrou |
| `decisao.json` | a regra que decidiu, o motivo e a evidência (qual documento, qual linha do TMS) |
| `*_antes_de_aprovar.png` + `aprovacao.json` | a tela no instante do clique e o resultado |

Visão geral: `python src/validador.py --exportar decisoes.csv --desde AAAA-MM-DD`. Com o workflow
de registro ligado, a mesma informação vai para as abas `Log_Canhotos`, `Pendentes_Robo` (a lista
de trabalho da analista) e `Painel` (uma linha por rodada) da planilha.

**Retenção:** dossiês, planilhas de conferência, logs girados e o histórico detalhado do banco com
mais de `RETENCAO_DIAS` (padrão 90) são apagados — têm foto de canhoto com nome, CPF e assinatura.

---

## 7. Pipeline — validador + pagamentos numa rodada

`src/pipeline.py` (ou `iniciar_pipeline.bat`) roda:

| Etapa | O quê | Liga/desliga |
|---|---|---|
| 1. Validador | fila do portal → agente → decisão → aprova (ATIVO) ou registra (SOMBRA) | `MODO` |
| 2. Pagamentos | relatório de viagens (BI) + relatório do portal → cruzamento → paga no TMS | `PIPELINE_PAGAR` |
| 3. Conferência | `dados/conferencia_<dia>.xlsx`: robô × equipe | sempre |

Com `PIPELINE_PARALELO=1`, o validador e a **fase 1** do pagamento (pagar pendentes + baixar o
relatório de viagens) rodam ao mesmo tempo; a **fase 2** (relatório do portal, cruzamento, pagar
as novas) vem depois dos dois, para já trazer as aprovações da rodada.

**Por que o bot de pagamentos baixa relatórios:** o pagamento precisa do **CT-e** e do
**embarcador** de cada NF, que a tela de validação não mostra. O relatório de viagens filtra a
região de operação e confere NF + CT-e + embarcador (o que não bate vai para `Fila_Rejeitados`).

**Logs:** `dados/logs/central.log` (tudo de todas as etapas, uma linha por evento:
`data | RODADA | ETAPA | texto`, com dado pessoal mascarado), `pipeline.log` (uma linha por etapa)
e a aba `Painel`, que manda e-mail quando a rodada tem problema.

---

## 8. Quando algo falha

| Falha | O que o robô faz |
|---|---|
| Etapa sem escrever nada por 5 min (validador) ou 15 min (pagamentos) | o pipeline encerra a etapa e o Chrome dela e **recomeça** (até 2x); continua de onde parou |
| Navegador morre / internet cai no meio do ciclo | espera a internet voltar (até 5 min), **reabre o Chrome, reloga** e repete a ação; desistindo, o ciclo termina e a próxima rodada continua |
| TMS não carrega a página de login | recarrega até 3x |
| Gemini sobrecarregado (503/429/JSON cortado) | espera e tenta de novo (5, 15, 25 s); releitura que falha → ocorrência relida no próximo ciclo, nunca decidida pela metade |
| Ocorrência "em validação por outro usuário" | até 5 rodadas de nova tentativa no ciclo; antes de cada uma confere se ela ainda está na fila |
| Chrome que sobrou de ciclo interrompido | fechado sozinho antes de abrir o novo (só o do perfil do robô) |
| Planilha (Apps Script) recusa ou não responde | o cruzamento **para** (não reenvia para a fila o que já estava lá); a atualização de status tenta 3x e a linha volta na próxima leitura |
| Pagamento depois de queda | depois que o botão Pagar foi clicado, a NF **nunca** é repetida automaticamente; o TMS também recusa pagar duas vezes a mesma viagem |

---

## 9. Riscos e pendências conhecidos

| Item | Situação |
|---|---|
| Várias NF numa ocorrência | regra 1b (todas precisam estar nos documentos); sem caminho pelo TMS |
| Tabela do TMS paginada | só a primeira página é lida (aviso no log); na dúvida o resultado é humano, não aprovação |
| Mesmo usuário no TMS para validador e pagamentos | testado: as duas sessões convivem; o ideal é um usuário de serviço por robô |
| Plano do Gemini | usar chave paga (no plano gratuito o conteúdo enviado pode ser usado para treino) |
