"""
Cruzamento: canhotos APROVADOS no portal × relatório de viagens do BI, pela chave NF + CT-e, com
conferência do embarcador. O que bate (e ainda não está na fila) vai para a fila de pagamentos;
o que não bate vai para Fila_Rejeitados com o motivo.
"""
import csv
import re
import logging
from openpyxl import load_workbook
from datetime import datetime

import planilha_api


logger = logging.getLogger(__name__)

class MotorCruzamento:
    def __init__(self, caminho_portal_comprovantes, caminho_gestao):
        self.caminho_portal_comprovantes = caminho_portal_comprovantes
        self.caminho_gestao = caminho_gestao

    def _limpar_razao_social(self, nome):
        if not nome:
            return ""
        nome = str(nome).upper()
        nome = re.sub(r'[^\w\s]', ' ', nome)
        nome = re.sub(r'\b(LTDA|S A|SA|S|A|ME|EPP|EIRELI|INC)\b', '', nome)
        nome_limpo = ' '.join(nome.split())

        # --- ALIAS (APELIDO) PARA A CLIENTE NI ---
        if "CLIENTE NI" in nome_limpo or "NI AGRO" in nome_limpo or "COOPERATIVA CLIENTE NI" in nome_limpo:
            return "CLIENTE NI"

        # --- ALIAS (APELIDO) PARA Cliente Eta ---
        if "CLIENTE ETA DO BRASIL" in nome_limpo or "CLIENTE ETA AGRONEGOCIO" in nome_limpo:
            return "CLIENTE ETA AGRONEGOCIO"

        # --- ALIAS (APELIDO) PARA CLIENTE DELTA INDUSTRIA ---
        if "CLIENTE DELTA I INDUSTRIA" in nome_limpo or "CLIENTE DELTA INDUSTRIA" in nome_limpo:
            return "CLIENTE DELTA INDUSTRIA"

        # --- ALIAS (APELIDO) PARA CLIENTE OMICRON ---
        # MARCA OMICRON é marca da CLIENTE OMICRON: o portal chama de "MARCA OMICRON ALIMENTOS" e o
        # relatório de viagens agrupa como "CLIENTE OMICRON" (dono do processo — viagens desse cliente iam
        # para a Fila_Rejeitados por "Divergência Embarcador").
        if "MARCA OMICRON" in nome_limpo or "CLIENTE OMICRON" in nome_limpo:
            return "CLIENTE OMICRON"

        return nome_limpo

    def _limpar_numero(self, valor):
        v = str(valor or "").strip()
        if v.endswith('.0'):
            v = v[:-2]
        return v

    def _tratar_portal_comprovantes(self):
        logger.info("Lendo Portal de comprovantes...")
        wb = load_workbook(self.caminho_portal_comprovantes, data_only=True)
        ws = wb.active

        headers = [str(cell.value).strip() if cell.value else "" for cell in ws[1]]
        try:
            idx_canhoto = headers.index("Canhoto")
            idx_cte = headers.index("CTE")
            idx_numero = headers.index("Número")
            idx_embarcador = headers.index("Segmento embarcador")
        except ValueError as e:
            logger.error(f"Erro: Colunas não encontradas no portal. {e}")
            return []

        dados = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            canhoto = str(row[idx_canhoto] or "").strip().upper()
            if canhoto == 'APROVADO':
                cte_raw = self._limpar_numero(row[idx_cte])
                cte = cte_raw.split('-')[-1].strip() if '-' in cte_raw else cte_raw

                nfe = self._limpar_numero(row[idx_numero])

                emb_raw = row[idx_embarcador] or ""
                emb_limpo = self._limpar_razao_social(emb_raw)

                if nfe and cte:
                    dados.append({
                        'CTE_MATCH': cte,
                        'NF_MATCH': nfe,
                        'EMBARCADOR_MATCH_OK': emb_limpo
                    })
        return dados

    def _tratar_gestao_viagem(self):
        logger.info("Lendo relatório de viagens e desmembrando notas...")
        dados = []
        ultimo_grupo = ""

        with open(self.caminho_gestao, mode='r', encoding='utf-16') as f:
            reader = csv.DictReader(f, delimiter='\t')
            for row in reader:
                grupo_atual = str(row.get('GRUPO_NEGOCIADOR', '')).strip()
                if grupo_atual:
                    ultimo_grupo = grupo_atual
                else:
                    grupo_atual = ultimo_grupo

                cte_raw = self._limpar_numero(row.get('CTE', ''))
                cte = cte_raw.split('/')[0].strip()

                nfe_raw = self._limpar_numero(row.get('NOTAS', ''))
                emb_limpo = self._limpar_razao_social(grupo_atual)

                # ATUALIZAÇÃO 3: Desmembrando notas com vírgulas e barras
                if nfe_raw and cte:
                    for pedaco_nf in nfe_raw.split(','):
                        nf = pedaco_nf.split('/')[0].strip()
                        if nf:
                            dados.append({
                                'CTE_MATCH': cte,
                                'NF_MATCH': nf,
                                'EMBARCADOR_MATCH_GESTAO': emb_limpo
                            })
        return dados

    def buscar_viagens_ja_pagas(self):
        """
        Chaves NF_CTE já na fila de pagamentos. Erro aqui PARA o cruzamento (ErroPlanilha): a versão
        original devolvia lista vazia, e o cruzamento reenviaria para a fila viagens que já estavam
        nela — trabalho em dobro e risco de tentativa de pagamento repetida.
        """
        logger.info("Consultando Google Sheets para evitar viagens repetidas...")
        return planilha_api.chamar_lista({"action": "get_todas_chaves"}, timeout=60)

    def buscar_viagens_ja_rejeitadas(self):
        logger.info("Consultando Fila_Rejeitados para evitar duplicidade de erros...")
        return planilha_api.chamar_lista({"action": "get_chaves_rejeitadas"}, timeout=60)

    def executar_cruzamento(self):
        lista_ok = self._tratar_portal_comprovantes()
        lista_gestao = self._tratar_gestao_viagem()

        logger.info("Realizando o Cruzamento com chaves compostas (NF + CTE)...")

        dict_gestao = {}
        for item in lista_gestao:
            chave_gv = f"{item['NF_MATCH']}_{item['CTE_MATCH']}"
            dict_gestao[chave_gv] = item

        viagens_final = []
        viagens_rejeitadas = []

        # O robô agora mapeia a memória das DUAS planilhas antes de começar
        chaves_existentes_pagamento = set(self.buscar_viagens_ja_pagas())
        chaves_existentes_rejeitadas = set(self.buscar_viagens_ja_rejeitadas())

        for item_ok in lista_ok:
            nf_ok = item_ok['NF_MATCH']
            cte_ok = item_ok['CTE_MATCH']
            emb_ok = item_ok['EMBARCADOR_MATCH_OK']

            chave_busca = f"{nf_ok}_{cte_ok}"
            match_encontrado = False
            motivo_rejeicao = "" # Inicia o motivo vazio

            if chave_busca in dict_gestao:
                emb_gv = dict_gestao[chave_busca]['EMBARCADOR_MATCH_GESTAO']

                # Valida o embarcador
                if emb_ok and emb_gv and ((emb_ok in emb_gv) or (emb_gv in emb_ok)):
                    if chave_busca not in chaves_existentes_pagamento:
                        viagens_final.append({
                            "EMBARCADOR_MATCH_OK": item_ok['EMBARCADOR_MATCH_OK'],
                            "CTE_MATCH": cte_ok,
                            "NF_MATCH": nf_ok
                        })
                        chaves_existentes_pagamento.add(chave_busca)
                    match_encontrado = True
                else:
                    motivo_rejeicao = f"Divergência Embarcador (OK: {emb_ok} | GV: {emb_gv})"
            else:
                motivo_rejeicao = "NF e CTE não encontrados na planilha de relatório de viagens"

            # Se falhou e AINDA NÃO ESTÁ na Fila de Rejeitados, adiciona à lista
            if not match_encontrado:
                if chave_busca not in chaves_existentes_rejeitadas:
                    viagens_rejeitadas.append({
                        "EMBARCADOR": item_ok['EMBARCADOR_MATCH_OK'],
                        "CTE": cte_ok,
                        "NF": nf_ok,
                        "DATA_CRIACAO": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                        "MOTIVO": motivo_rejeicao # Envia o motivo exato
                    })
                    chaves_existentes_rejeitadas.add(chave_busca)

        logger.info(f"Cruzamento concluído: {len(viagens_final)} Sucessos | {len(viagens_rejeitadas)} Rejeitados novos.")

        return viagens_final, viagens_rejeitadas