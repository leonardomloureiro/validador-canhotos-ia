// ═══════════════════════════════════════════════════════════════════════════
// Nó Code "MONTA ERRO" — workflow CANHOTO - LEITOR IA
// Mode: Run Once for All Items · Language: JavaScript
//
// Recebe dois tipos de falha e devolve sempre o mesmo formato ao Python:
//   · a saída de ERRO dos nós LÊ PDF / LÊ IMAGEM (Gemini fora, cota estourada, etc.);
//   · a saída Fallback do Switch (arquivo que não é PDF nem imagem).
// O Python recebe ok:false, registra o erro e tenta de novo no próximo ciclo.
// ═══════════════════════════════════════════════════════════════════════════

const recebido = $('RECEBE ARQUIVO').first();
const entrada = recebido.json.body || {};
const mime = recebido.binary?.arquivo?.mimeType || 'desconhecido';
const j = $input.first().json || {};

const mensagem =
  j.error?.message ||
  j.error?.description ||
  (typeof j.error === 'string' ? j.error : '') ||
  j.message ||
  `tipo de arquivo não suportado: ${mime}`;

return [{
  json: {
    ok: false,
    ocorrencia: entrada.ocorrencia ?? '',
    arquivo_id: entrada.arquivo_id ?? '',
    erro: String(mensagem).slice(0, 500),
    execucao_n8n: $execution.id,
  },
}];
