// ═══════════════════════════════════════════════════════════════════════════
// Nó Code "CONFERE FORMATO" — workflow CANHOTO - LEITOR IA
// Mode: Run Once for All Items · Language: JavaScript
//
// Recebe a resposta do Gemini (de LÊ PDF ou de LÊ IMAGEM), tira o JSON de dentro do
// texto e devolve o pacote que o Python espera. NÃO decide nada sobre o canhoto: só
// confere se a leitura veio no formato certo. Quem decide é o regras.py.
//
// Os dois nós do Gemini ligam AQUI, na mesma entrada. Isso é seguro neste workflow
// porque cada execução recebe UM arquivo e só um dos dois ramos roda.
// ═══════════════════════════════════════════════════════════════════════════

const VERSAO_PROMPT = 'v5';                 // mude junto com agentes/leitor-canhoto.md

// O que o Python mandou (campos de texto do formulário). Lido pelo NOME do nó.
const entrada = $('RECEBE ARQUIVO').first().json.body || {};

// Releitura pede o modelo forte (modelo=forte). Os nomes têm de ser os mesmos da expressão
// do campo Model em LÊ PDF / LÊ IMAGEM (N8N.md §1.3).
const MODELO = entrada.modelo === 'forte' ? 'gemini-3.5-flash' : 'gemini-3.5-flash-lite';
const item = $input.first().json;

// O texto do Gemini aparece em lugares diferentes conforme a versão do nó e a opção
// "Simplify Output". Tentamos todos.
const texto =
  item?.content?.parts?.[0]?.text ??
  item?.candidates?.[0]?.content?.parts?.[0]?.text ??
  item?.text ??
  item?.output ??
  '';

const base = {
  ocorrencia: entrada.ocorrencia ?? '',     // ecoado: o Python confere que a resposta é dele
  arquivo_id: entrada.arquivo_id ?? '',
  versao_prompt: VERSAO_PROMPT,
  modelo: item.modelVersion || MODELO,
  execucao_n8n: $execution.id,              // para achar esta execução no histórico do n8n
};

function erro(mensagem) {
  return [{ json: { ...base, ok: false, erro: mensagem, bruto: String(texto).slice(0, 2000) } }];
}

// Resposta cortada: alguém pôs "Length of Description (Max Tokens)" nas Options do nó do
// Gemini (o padrão dela é 300). Tire a opção — ver N8N.md §1.3.
if (item.finishReason === 'MAX_TOKENS') return erro('resposta cortada pelo limite de tokens (tire a opção Max Tokens do nó do Gemini)');
if (!texto) return erro(`o Gemini não devolveu texto (finishReason: ${item.finishReason || '?'})`);

// Tira cercas de markdown e qualquer texto antes do primeiro { ou depois do último }.
const limpo = String(texto).trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
const ini = limpo.indexOf('{');
const fim = limpo.lastIndexOf('}');
if (ini < 0 || fim < ini) return erro('a resposta do Gemini não tem JSON');

let leitura;
try {
  leitura = JSON.parse(limpo.slice(ini, fim + 1));
} catch (e) {
  return erro('JSON inválido: ' + e.message);
}
if (!Array.isArray(leitura.documentos)) return erro('o JSON não tem a lista "documentos"');

return [{ json: { ...base, ok: true, leitura } }];
