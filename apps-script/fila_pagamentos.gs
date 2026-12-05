/**
 * API da fila de pagamentos (Google Apps Script, publicado como app da Web).
 * Cópia de referência do que roda no projeto do Apps Script. Ao mudar aqui, cole lá e publique:
 * Implantar → Gerenciar implantações → lápis → Nova versão (NÃO criar implantação nova: muda a
 * URL, que o robô guarda no cofre como SHEET_API_URL).
 *
 * Propriedades do script (Configurações do projeto → Propriedades do script) — nada disso fica
 * no código:
 *   API_TOKEN    o mesmo token do robô (gerado por `python src/cofre.py token-planilha`)
 *   ID_PLANILHA  o ID da planilha de pagamentos
 *
 * Segurança (ver SEGURANCA.md):
 *   · toda chamada exige o token, conferido ANTES de abrir a planilha, com comparação em tempo
 *     constante (não vaza, pelo tempo de resposta, quantos caracteres acertou);
 *   · token curto ou ausente nas propriedades = API fechada (falha fechada, nunca aberta);
 *   · `row_index` só aceita linha de dados existente (nunca o cabeçalho, nunca fora da planilha);
 *   · texto vindo do robô que começa com = + - @ é gravado como texto (sem injeção de fórmula);
 *   · erro interno não devolve a mensagem/stack para quem chamou (fica no log do Apps Script).
 */
function doPost(e) {
  try {
    var data;
    try {
      data = JSON.parse(e.postData.contents);
    } catch (errJson) {
      return json_({"status": "requisicao_invalida"});
    }

    var props = PropertiesService.getScriptProperties();
    if (!tokenValido_(props.getProperty("API_TOKEN"), data.token)) {
      return json_({"status": "nao_autorizado"});
    }

    var ss = SpreadsheetApp.openById(props.getProperty("ID_PLANILHA"));
    var sheetFila = ss.getSheetByName("Fila_Pagamentos");
    var action = data.action;

    // 1. LER AS PENDÊNCIAS
    if (action === "get_pendentes") {
      var rows = sheetFila.getDataRange().getValues();
      var pendentes = [];
      for (var i = 1; i < rows.length; i++) {
        var situacao = rows[i][4] ? rows[i][4].toString().trim() : "";
        if (situacao === "" ||
            situacao.indexOf("Erro: Sistema apagou o fornecedor saldo") !== -1 ||
            situacao.indexOf("Erro: Falha na tentativa de pagamento") !== -1 ||
            situacao.indexOf("Pagamento Pendente") !== -1) {
          pendentes.push({
            row_index: i + 1,
            embarcador: rows[i][0],
            cte: rows[i][1] ? rows[i][1].toString().trim() : "",
            nfe: rows[i][2] ? rows[i][2].toString().trim() : ""
          });
        }
      }
      return json_(pendentes);
    }

    // 2. ATUALIZAR FILA — D: Data Execução · E: Situação · F: Log Automação
    if (action === "update_status") {
      var rowIndex = Number(data.row_index);
      if (!Number.isInteger(rowIndex) || rowIndex < 2 || rowIndex > sheetFila.getLastRow()) {
        return json_({"status": "requisicao_invalida"});
      }
      var dataExecucao = String(data.data_execucao || "");
      var logAutomacao = String(data.log_automacao || "");
      if (dataExecucao !== "") sheetFila.getRange(rowIndex, 4).setValue(texto_(dataExecucao));
      sheetFila.getRange(rowIndex, 5).setValue(texto_(String(data.status || "")));
      if (logAutomacao !== "") sheetFila.getRange(rowIndex, 6).setValue(texto_(logAutomacao));
      return json_({"status": "success"});
    }

    // 3. CHAVES JÁ NA FILA (NF_CTE)
    if (action === "get_todas_chaves") {
      return json_(chaves_(sheetFila));
    }

    // 4. INSERIR NOVAS VIAGENS — [Embarcador, CTE, NFE, Data, Situação, Log]
    if (action === "inserir_novas_viagens") {
      var novas = data.viagens;
      if (novas && novas.length > 0) {
        var linhas = novas.map(function (v) {
          return [texto_(v.embarcador), texto_(v.cte), texto_(v.nfe), "", "", ""];
        });
        sheetFila.getRange(sheetFila.getLastRow() + 1, 1, linhas.length, 6).setValues(linhas);
      }
      return json_({"status": "success"});
    }

    // 5. CHAVES JÁ REJEITADAS (evita duplicar na Fila_Rejeitados)
    if (action === "get_chaves_rejeitadas") {
      var sheetRej = ss.getSheetByName("Fila_Rejeitados");
      return json_(sheetRej ? chaves_(sheetRej) : []);
    }

    // 6. INSERIR REJEITADAS — [Embarcador, CTE, NF, Data criação, Motivo]
    if (action === "inserir_rejeitadas") {
      var sheetRejeitados = ss.getSheetByName("Fila_Rejeitados");
      var viagens = data.viagens;
      if (viagens && viagens.length > 0) {
        for (var k = 0; k < viagens.length; k++) {
          sheetRejeitados.appendRow([texto_(viagens[k].EMBARCADOR), texto_(viagens[k].CTE), texto_(viagens[k].NF),
                                     texto_(viagens[k].DATA_CRIACAO), texto_(viagens[k].MOTIVO)]);
        }
      }
      return json_({"status": "success"});
    }

    return json_({"status": "acao_desconhecida"});
  } catch (err) {
    console.error(err);  // detalhe só no log do Apps Script, nunca na resposta
    return json_({"status": "script_error"});
  }
}

/** Compara o token recebido com o guardado em tempo constante. Sem token configurado: fecha. */
function tokenValido_(esperado, recebido) {
  if (!esperado || esperado.length < 32 || typeof recebido !== "string") return false;
  var a = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, esperado, Utilities.Charset.UTF_8);
  var b = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, recebido, Utilities.Charset.UTF_8);
  var diferenca = 0;
  for (var i = 0; i < a.length; i++) diferenca |= (a[i] ^ b[i]);
  return diferenca === 0;
}

/** Texto que começaria uma fórmula (= + - @) vai com apóstrofo: a planilha guarda como texto. */
function texto_(valor) {
  var s = (valor === null || valor === undefined) ? "" : String(valor);
  return /^[=+\-@]/.test(s) ? "'" + s : s;
}

function chaves_(sheet) {
  var rows = sheet.getDataRange().getValues();
  var chaves = [];
  for (var i = 1; i < rows.length; i++) {
    var cte = rows[i][1] ? rows[i][1].toString().trim() : "";
    var nfe = rows[i][2] ? rows[i][2].toString().trim() : "";
    if (nfe !== "" && cte !== "") chaves.push(nfe + "_" + cte);
  }
  return chaves;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
