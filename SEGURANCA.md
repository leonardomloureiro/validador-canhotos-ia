# Segurança — o que foi corrigido na vitrine

Esta vitrine nasceu de um robô que roda em produção. Antes de publicar, o código passou por uma
revisão de segurança. Cada item abaixo diz **o problema na versão original** (descrito em termos
genéricos, sem nenhum valor real) e **o que a vitrine faz**. Os testes em
`testes/test_seguranca.py` garantem que as correções não voltem.

> A versão original já tinha passado por uma rodada de correções (cofre de credenciais, HTTPS
> conferido, token na API da planilha, retenção de dados). A vitrine fecha o que ainda estava
> aberto e remove os "interruptores de emergência" que permitiam desligar essas proteções.

---

## 1. Corrigido na vitrine

| # | Ponto | Problema na versão original | O que a vitrine faz |
|---|---|---|---|
| 1 | **Conferência do certificado HTTPS** | Por causa de um proxy corporativo que reassina o HTTPS, parte das chamadas tinha usado `verify=False` e `urllib3.disable_warnings`. Depois da primeira correção ainda restavam: uma chave `TLS_VERIFICAR=0` no `.env` que desligava a conferência, um `disable_warnings` executado no import do bot de pagamentos, e a falha ao carregar o `truststore` era engolida em silêncio. | `src/tls.py` injeta o repositório de certificados do sistema (`truststore`) e **não existe chave para desligar**. Nenhum `verify=` nas chamadas; nenhum `disable_warnings`. Sem `truststore`, o `requests` continua conferindo pelo `certifi` e o log avisa. Um teste varre o código atrás de `verify=False`, `disable_warnings` e `TLS_VERIFICAR`. |
| 2 | **Driver do navegador** | Um dos módulos usava `webdriver_manager`/`ChromeDriverManager`, que baixa um executável da internet a cada execução (cadeia de suprimentos sem controle). | Removido. O Selenium 4.6+ gerencia o driver (Selenium Manager). Teste impede a volta. |
| 3 | **Segredos** | Os segredos já tinham ido para o cofre do Windows, mas o nome do serviço no cofre identificava uma pessoa, havia uma chave de um robô fora deste pipeline, e os `.env.exemplo` da origem não davam garantia de estar sem valor real (por isso não foram reaproveitados). | `src/cofre.py` com nome de serviço genérico (`COFRE_SERVICO`), lista explícita de segredos (`TMS_SENHA`, `PORTAL_SENHA`, `BI_SENHA`, `N8N_HEADER_VALOR`, `SHEET_API_URL`, `SHEET_API_TOKEN`), carregados **depois** do `load_dotenv` (um `override=True` depois apagaria o cofre). `.env.exemplo` só com nomes de chave e valores de exemplo `*.invalid`. `python src/cofre.py listar` mostra só o tamanho, nunca o valor. |
| 4 | **API da planilha (Apps Script)** | Já exigia token, mas: comparava com `!==` (comparação que pode vazar, pelo tempo de resposta, quantos caracteres acertou); só conferia depois de abrir a planilha; sem token configurado nas propriedades, a regra dependia de detalhe de implementação; devolvia a mensagem de erro interna (`err.toString()`) para quem chamasse; aceitava qualquer `row_index` (dava para sobrescrever o cabeçalho ou qualquer linha); gravava texto vindo de fora sem proteção contra fórmula. | `apps-script/fila_pagamentos.gs`: token conferido **antes de tudo**, por SHA-256 + comparação em tempo constante; token ausente ou curto (< 32) = API fechada; erro interno só no log do Apps Script; `row_index` só aceita linha de dados existente; texto que começa com `= + - @` é gravado como texto (sem injeção de fórmula). |
| 5 | **Chamadas do Python à planilha** | Cada chamada montava o próprio `requests.post`. Duas não tinham `timeout` nem olhavam a resposta (registravam "inserido com sucesso" mesmo quando o Apps Script recusava). As consultas "chaves já na fila" e "já rejeitadas" devolviam **lista vazia em caso de erro** — o cruzamento então reenviaria para a fila viagens que já estavam lá (falha aberta, com risco de tentativa de pagamento repetida). | `src/planilha_api.py`: um ponto só, sempre com token, HTTPS, `timeout` e resposta conferida (status, HTML de login, recusas). As consultas usadas para evitar duplicidade **falham fechado**: sem resposta válida, o cruzamento para e nada é reenviado. |
| 6 | **Webhook do n8n** | Usava autenticação por cabeçalho, mas, se o valor estivesse vazio, a requisição saía **sem** o cabeçalho (falha aberta e silenciosa); URL `http://` era aceita. | `config.problema_webhook()`: sem o valor do cabeçalho (do cofre) ou sem HTTPS, o robô **não envia** o arquivo e registra o motivo. A URL fica no `.env` (não é segredo: sem o cabeçalho o n8n responde 403); o valor do cabeçalho fica no cofre. |
| 7 | **Dado pessoal no log** | O motivo das decisões ("motorista 'NOME' e placa XXX batem…") ia inteiro para o log e para o `central.log`, que guarda a saída crua dos subprocessos; o login (usuário) aparecia no log dos preenchimentos. | `src/mascarar.py`: filtro + formatter de logging em todos os handlers (inclusive o texto de exceções) e no `central.log`: CPF vira `***.456.789-**`, placa `A****23`, nome do motorista `J*** D*** S***`. Campos de login não vão para o log (`sensivel=True` / `ocultar_log=True`). O dado completo continua só onde é necessário (dossiê local com retenção, planilha da equipe). |
| 8 | **Travas e arquivos de estado** | A trava do pipeline fazia "existe? → escreve" (corrida entre dois disparos do agendador); o bot de pagamentos não tinha trava de processo (duas instâncias poderiam trabalhar na mesma fila de pagamentos); os arquivos JSON de estado eram gravados direto (queda no meio = JSON corrompido = estado perdido). | `src/trava.py`: trava criada com `O_CREAT \| O_EXCL` (atômica) com pid do dono e limpeza de trava órfã, usada pelo validador, pelo pipeline e — novo — pelo bot de pagamentos. Estado gravado com arquivo temporário + `os.replace` (atômico). |
| 9 | **Disfarce de automação** | O navegador do bot de pagamentos desligava os sinais de automação do Chrome e fixava um User-Agent falso e desatualizado. | Removido: o robô se apresenta como o Chrome que é. Teste impede a volta. |
| 10 | **Onde ficam os arquivos** | O bot de pagamentos baixava relatórios (com dados de viagens) na **pasta do código** e a "faxina" apagava `*.csv`/`*.xlsx` dessa pasta; o pipeline procurava relatórios também na pasta Downloads do usuário. | Tudo que o robô gera fica em `dados/` (dossiês, logs, perfis do Chrome, banco, downloads, estado), fora do código e no `.gitignore`. A pasta Downloads do usuário não é mais lida. |
| 11 | **Avisos do Python calados** | A planilha de conferência chamava `warnings.filterwarnings("ignore")` — calava **todos** os avisos, inclusive os de segurança. | Só o aviso específico do `openpyxl` é ignorado. |
| 12 | **`except:` nu no bot de pagamentos** | Vários `except:` sem tipo, que também engolem `KeyboardInterrupt`/`SystemExit` (o robô não parava no Ctrl+C no meio de um pagamento). | `except Exception:`. |
| 13 | **Códigos de operação no código** | O código da operação de cartão e o tipo de favorecido do pagamento eram constantes no fonte. | Vêm do `.env` (`PAG_CARTAO_OPERACAO`, `PAG_FAVORECIDO`); sem eles o pagamento não prossegue. |
| 14 | **Valor do `.env` dentro de XPath** | (novo na vitrine) a região do relatório de BI virou configuração. | `BI_REGIAO` com aspas é recusado antes de entrar na expressão XPath. |
| 15 | **Identificação de terceiros** | Comentários descreviam em detalhe uma fragilidade de acesso a documentos no portal do fornecedor. | A vitrine não descreve a fragilidade; o robô baixa sempre com a sessão autenticada e confere o tipo do arquivo pelos bytes. Fragilidade de sistema de terceiro é para reportar ao fornecedor, não para publicar. |

## 2. Controles que já existiam e foram mantidos

- **A IA só transcreve; o código decide.** O Gemini nunca recebe a NF esperada; a aprovação é
  comparação exata em `src/regras.py`, com testes. Um documento "escrito para enganar a IA" não
  faz o robô aprovar — no máximo, ele lê um número que o código não aceita.
- **Chave de acesso conferida pelo dígito verificador** — a única conferência matemática de que a
  IA leu os 44 dígitos sem errar.
- **O robô nunca recusa:** o que não bate vai para uma pessoa, com o motivo escrito.
- **Antes de cada aprovação** a decisão é refeita com as regras atuais a partir do dossiê; o robô
  confere o número da ocorrência no título, a NF da tela e o destino do botão; print antes do clique.
- **Pagamento:** só viagem com canhoto aprovado e NF + CT-e + embarcador cruzados; uma parcela por
  vez; aviso de "pagamento pendente" respeitado antes e depois do clique; depois do clique em
  Pagar, a NF nunca é repetida automaticamente.
- **Rastro completo:** banco local com a decisão de cada ocorrência, histórico de eventos, dossiê,
  `central.log` e painel por rodada com alerta por e-mail.
- **Retenção:** dossiês, conferências, logs girados e histórico detalhado apagados após
  `RETENCAO_DIAS` (padrão 90).
- **Senhas nunca vão para o log** (preenchimento direto no campo, sem registrar o valor).

## 3. Pendente — documentado, não resolvível no código

| Ponto | Por que importa | Depende de |
|---|---|---|
| Usuário de serviço no portal e no TMS | na origem os robôs usam o login de uma pessoa: aprovações e pagamentos aparecem em nome dela | TI |
| Senha fraca | uma das senhas de sistema usadas pelo robô era curta demais | dono do login / política de senha do sistema |
| Criptografia de disco no PC do robô | `dados/` guarda fotos de canhoto (nome, CPF, assinatura) e os perfis do Chrome guardam cookies de sessão | TI (BitLocker ou equivalente) |
| Plano pago do Gemini | no plano gratuito o conteúdo enviado pode ser usado para melhorar o produto | compra |
| Retenção no n8n | o histórico de execuções guarda o arquivo recebido; precisa de prazo de retenção configurado no servidor do n8n | quem administra o n8n |
| Apps Script publicado como "qualquer pessoa" | é exigência do app da Web para ser chamado por script; o controle é o token (item 4) | — (risco aceito, mitigado) |
| Saída de comandos de diagnóstico | `--testar-n8n` e `--relatorio` imprimem a leitura completa na tela do operador (sem máscara, por definição) | uso consciente |
| Fragilidade no portal do fornecedor | ver item 15 | fornecedor |

## 4. Como verificar

```bash
python -m unittest discover -s testes -v          # inclui testes/test_seguranca.py
python src/cofre.py listar                         # o que está no cofre (só tamanhos)
```
