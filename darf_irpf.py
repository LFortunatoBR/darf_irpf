import calendar
import datetime as dt
import hmac
import json
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor
import streamlit as st
from fpdf import FPDF

# ==============================================================================
# CONFIGURAÇÃO INICIAL DA PÁGINA
# ==============================================================================
st.set_page_config(
    page_title="Gestor de DARF & IRPF de Aluguéis",
    page_icon="🏠",
    layout="wide",
    initial_sidebar_state="expanded",
)

MESES_PT = {
    1: "Janeiro",
    2: "Fevereiro",
    3: "Março",
    4: "Abril",
    5: "Maio",
    6: "Junho",
    7: "Julho",
    8: "Agosto",
    9: "Setembro",
    10: "Outubro",
    11: "Novembro",
    12: "Dezembro",
}

# ==============================================================================
# AUTENTICAÇÃO VIA STREAMLIT SECRETS
# ==============================================================================
def verificar_login() -> bool:
    if "autenticado" not in st.session_state:
        st.session_state["autenticado"] = False

    if st.session_state["autenticado"]:
        return True

    st.markdown("### 🔒 Acesso Restrito — Gestor de DARF & IRPF (Aluguéis)")
    st.caption("Informe a senha configurada nos Secrets do Streamlit para acessar o sistema.")

    with st.form("form_login", clear_on_submit=False):
        senha_digitada = st.text_input("Senha de acesso", type="password")
        entrar = st.form_submit_button("Entrar", use_container_width=True)

    if entrar:
        senha_correta = str(st.secrets.get("APP_PASSWORD", ""))
        if not senha_correta:
            st.error("Segredo `APP_PASSWORD` não configurado em `.streamlit/secrets.toml` ou Streamlit Cloud.")
            return False
        if hmac.compare_digest(senha_digitada, senha_correta):
            st.session_state["autenticado"] = True
            st.rerun()
        else:
            st.error("Senha incorreta.")
    return False


# ==============================================================================
# CONEXÃO E INICIALIZAÇÃO DO BANCO NEON (POSTGRESQL)
# ==============================================================================
def _montar_url_neon() -> str:
    url = str(st.secrets.get("DATABASE_URL", "")).strip()
    if not url:
        raise RuntimeError("Segredo `DATABASE_URL` não encontrado nos Secrets do Streamlit.")
    if "sslmode=" not in url:
        separador = "&" if "?" in url else "?"
        url = f"{url}{separador}sslmode=require"
    return url


def get_conn():
    return psycopg2.connect(_montar_url_neon(), connect_timeout=15)


def run_query(sql: str, params: Tuple = ()) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
            return [dict(r) for r in rows]


def run_exec(sql: str, params: Tuple = ()) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()


# Faixas-base de referência (Tabela Progressiva vigente em 2026 — editável no app)
FAIXAS_MENSAIS_2026_PADRAO = [
    {"limite": 2428.80, "aliquota": 0.0, "deducao": 0.00},
    {"limite": 2826.65, "aliquota": 7.5, "deducao": 182.16},
    {"limite": 3751.05, "aliquota": 15.0, "deducao": 394.16},
    {"limite": 4664.68, "aliquota": 22.5, "deducao": 675.49},
    {"limite": None, "aliquota": 27.5, "deducao": 908.73},
]

FAIXAS_ANUAIS_2026_PADRAO = [
    {"limite": 29145.60, "aliquota": 0.0, "deducao": 0.00},
    {"limite": 33919.80, "aliquota": 7.5, "deducao": 2185.92},
    {"limite": 45012.60, "aliquota": 15.0, "deducao": 4729.92},
    {"limite": 55976.16, "aliquota": 22.5, "deducao": 8105.88},
    {"limite": None, "aliquota": 27.5, "deducao": 10904.76},
]


def inicializar_banco() -> None:
    ddl = """
    CREATE TABLE IF NOT EXISTS imoveis_admin (
        id SERIAL PRIMARY KEY,
        nome_imovel TEXT NOT NULL UNIQUE,
        administradora TEXT DEFAULT '',
        taxa_padrao_pct NUMERIC(6, 2) DEFAULT 0.00,
        tipo_inquilino_padrao TEXT DEFAULT 'PF',
        ativo BOOLEAN DEFAULT TRUE,
        criado_em TIMESTAMP DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS lancamentos_aluguel (
        id SERIAL PRIMARY KEY,
        data_recebimento DATE NOT NULL,
        ano INTEGER NOT NULL,
        mes INTEGER NOT NULL,
        imovel TEXT NOT NULL,
        administradora TEXT DEFAULT '',
        tipo_inquilino TEXT NOT NULL CHECK (tipo_inquilino IN ('PF', 'PJ')),
        valor_bruto NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        taxa_administradora NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        outras_exclusoes NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        irrf_retido_pj NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        outras_deducoes_legais NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        num_dependentes INTEGER NOT NULL DEFAULT 0,
        darf_pago BOOLEAN DEFAULT FALSE,
        observacao TEXT DEFAULT '',
        criado_em TIMESTAMP DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS regras_mensais (
        id SERIAL PRIMARY KEY,
        nome TEXT NOT NULL,
        vigencia_inicio DATE NOT NULL,
        vigencia_fim DATE NOT NULL,
        desconto_simplificado NUMERIC(14, 2) NOT NULL DEFAULT 607.20,
        deducao_dependente NUMERIC(14, 2) NOT NULL DEFAULT 189.59,
        usa_redutor_novo BOOLEAN NOT NULL DEFAULT TRUE,
        redutor_isencao_ate NUMERIC(14, 2) NOT NULL DEFAULT 5000.00,
        redutor_parcial_ate NUMERIC(14, 2) NOT NULL DEFAULT 7350.00,
        redutor_maximo NUMERIC(14, 2) NOT NULL DEFAULT 312.89,
        redutor_coef_a NUMERIC(14, 4) NOT NULL DEFAULT 978.6200,
        redutor_coef_b NUMERIC(14, 6) NOT NULL DEFAULT 0.133145,
        faixas_json TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS regras_anuais (
        ano_calendario INTEGER PRIMARY KEY,
        nome TEXT NOT NULL,
        desconto_simplificado_pct NUMERIC(6, 2) NOT NULL DEFAULT 20.00,
        desconto_simplificado_teto NUMERIC(14, 2) NOT NULL DEFAULT 16754.34,
        deducao_dependente_anual NUMERIC(14, 2) NOT NULL DEFAULT 2275.08,
        usa_redutor_novo BOOLEAN NOT NULL DEFAULT TRUE,
        redutor_isencao_ate NUMERIC(14, 2) NOT NULL DEFAULT 60000.00,
        redutor_parcial_ate NUMERIC(14, 2) NOT NULL DEFAULT 88200.00,
        redutor_maximo NUMERIC(14, 2) NOT NULL DEFAULT 2694.15,
        redutor_coef_a NUMERIC(14, 4) NOT NULL DEFAULT 8429.7300,
        redutor_coef_b NUMERIC(14, 6) NOT NULL DEFAULT 0.095575,
        faixas_json TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS parametros_anuais_usuario (
        ano_calendario INTEGER PRIMARY KEY,
        outras_rendas_tributaveis NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        outro_irrf_retido NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        outras_deducoes_completa NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
        num_dependentes_anual INTEGER NOT NULL DEFAULT 0
    );
    """
    run_exec(ddl)

    # Seed inicial de regras mensais se estiver vazio
    exist_m = run_query("SELECT COUNT(*) AS qtd FROM regras_mensais")[0]["qtd"]
    if exist_m == 0:
        run_exec(
            """
            INSERT INTO regras_mensais (
                nome, vigencia_inicio, vigencia_fim,
                desconto_simplificado, deducao_dependente,
                usa_redutor_novo, redutor_isencao_ate, redutor_parcial_ate,
                redutor_maximo, redutor_coef_a, redutor_coef_b, faixas_json
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                "Regra Vigente 2026 (Isenção até R$ 5.000 + Redutor até R$ 7.350)",
                dt.date(2026, 1, 1),
                dt.date(2026, 12, 31),
                607.20,
                189.59,
                True,
                5000.00,
                7350.00,
                312.89,
                978.6200,
                0.133145,
                json.dumps(FAIXAS_MENSAIS_2026_PADRAO),
            ),
        )
        run_exec(
            """
            INSERT INTO regras_mensais (
                nome, vigencia_inicio, vigencia_fim,
                desconto_simplificado, deducao_dependente,
                usa_redutor_novo, redutor_isencao_ate, redutor_parcial_ate,
                redutor_maximo, redutor_coef_a, redutor_coef_b, faixas_json
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                "Projeção 2027+ (Editável conforme novas leis)",
                dt.date(2027, 1, 1),
                dt.date(2035, 12, 31),
                607.20,
                189.59,
                True,
                5000.00,
                7350.00,
                312.89,
                978.6200,
                0.133145,
                json.dumps(FAIXAS_MENSAIS_2026_PADRAO),
            ),
        )

    # Seed inicial de regras anuais se estiver vazio
    exist_a = run_query("SELECT COUNT(*) AS qtd FROM regras_anuais")[0]["qtd"]
    if exist_a == 0:
        for ano_cal, titulo in [
            (2026, "Ano-Calendário 2026 (DIRPF 2027) — Referência Nova Lei"),
            (2027, "Ano-Calendário 2027 (DIRPF 2028) — Editável"),
            (2028, "Ano-Calendário 2028 (DIRPF 2029) — Editável"),
        ]:
            run_exec(
                """
                INSERT INTO regras_anuais (
                    ano_calendario, nome, desconto_simplificado_pct,
                    desconto_simplificado_teto, deducao_dependente_anual,
                    usa_redutor_novo, redutor_isencao_ate, redutor_parcial_ate,
                    redutor_maximo, redutor_coef_a, redutor_coef_b, faixas_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ano_calendario) DO NOTHING
                """,
                (
                    ano_cal,
                    titulo,
                    20.00,
                    16754.34,
                    2275.08,
                    True,
                    60000.00,
                    88200.00,
                    2694.15,
                    8429.7300,
                    0.095575,
                    json.dumps(FAIXAS_ANUAIS_2026_PADRAO),
                ),
            )


# ==============================================================================
# UTILITÁRIOS DE FORMATAÇÃO E MOTOR TRIBUTÁRIO
# ==============================================================================
def brl(valor: float) -> str:
    s = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def ultimo_dia_util_mes_seguinte(ano: int, mes: int) -> dt.date:
    if mes == 12:
        prox_ano, prox_mes = ano + 1, 1
    else:
        prox_ano, prox_mes = ano, mes + 1
    ultimo_dia = calendar.monthrange(prox_ano, prox_mes)[1]
    data_venc = dt.date(prox_ano, prox_mes, ultimo_dia)
    while data_venc.weekday() >= 5:  # 5=Sábado, 6=Domingo
        data_venc -= dt.timedelta(days=1)
    return data_venc


def calcular_imposto_progressivo(base_calculo: float, faixas: List[Dict[str, Any]]) -> Tuple[float, float]:
    """Retorna (imposto_tabela, aliquota_marginal_aplicada)."""
    if base_calculo <= 0:
        return 0.0, 0.0

    faixas_ord = sorted(
        faixas,
        key=lambda x: float("inf") if x.get("limite") in (None, "", 0) else float(x["limite"]),
    )
    for f in faixas_ord:
        lim = f.get("limite")
        aliq = float(f["aliquota"])
        ded = float(f["deducao"])
        if lim in (None, "", 0) or base_calculo <= float(lim):
            imposto = max(0.0, (base_calculo * (aliq / 100.0)) - ded)
            return round(imposto, 2), aliq
    return 0.0, 0.0


def obter_regra_mensal_para_data(regras: List[Dict[str, Any]], data_ref: dt.date) -> Optional[Dict[str, Any]]:
    for r in regras:
        if r["vigencia_inicio"] <= data_ref <= r["vigencia_fim"]:
            return r
    return regras[-1] if regras else None


def calcular_darf_anual_mes_a_mes(
    lancamentos: List[Dict[str, Any]],
    regras_mensais: List[Dict[str, Any]],
    ano: int,
) -> pd.DataFrame:
    """
    Calcula o DARF (Carnê-Leão 0190) de janeiro a dezembro para o ano escolhido.
    - Apenas recebimentos de PF entram na base do Carnê-Leão mensal.
    - Recebimentos de PJ são consolidados à parte (IRRF retido na fonte).
    - Um mesmo imóvel pode mudar de PJ para PF (ou vice-versa) no meio do ano:
      cada lançamento respeita o tipo vigente na data daquele recebimento.
    - Acumula DARF menor que R$ 10,00 para o mês subsequente.
    """
    linhas = []
    acumulado_menor_10 = 0.0

    for mes in range(1, 13):
        itens_mes = [l for l in lancamentos if int(l["ano"]) == ano and int(l["mes"]) == mes]
        itens_pf = [l for l in itens_mes if l["tipo_inquilino"] == "PF"]
        itens_pj = [l for l in itens_mes if l["tipo_inquilino"] == "PJ"]

        bruto_pf = sum(float(l["valor_bruto"]) for l in itens_pf)
        taxa_admin_pf = sum(float(l["taxa_administradora"]) for l in itens_pf)
        outras_excl_pf = sum(float(l["outras_exclusoes"]) for l in itens_pf)
        rend_trib_pf = max(0.0, bruto_pf - taxa_admin_pf - outras_excl_pf)
        ded_legais_pf = sum(float(l["outras_deducoes_legais"]) for l in itens_pf)
        max_dep_pf = max([int(l["num_dependentes"]) for l in itens_pf], default=0)

        bruto_pj = sum(float(l["valor_bruto"]) for l in itens_pj)
        taxa_admin_pj = sum(float(l["taxa_administradora"]) for l in itens_pj)
        outras_excl_pj = sum(float(l["outras_exclusoes"]) for l in itens_pj)
        rend_trib_pj = max(0.0, bruto_pj - taxa_admin_pj - outras_excl_pj)
        irrf_pj = sum(float(l["irrf_retido_pj"]) for l in itens_pj)

        data_ref = dt.date(ano, mes, 15)
        regra = obter_regra_mensal_para_data(regras_mensais, data_ref)

        if regra and rend_trib_pf > 0:
            faixas = json.loads(regra["faixas_json"])
            desc_simplificado = float(regra["desconto_simplificado"])
            total_ded_legais = ded_legais_pf + (max_dep_pf * float(regra["deducao_dependente"]))

            if desc_simplificado >= total_ded_legais:
                regime_usado = "Simplificado Mensal"
                deducao_aplicada = desc_simplificado
            else:
                regime_usado = "Deduções Legais"
                deducao_aplicada = total_ded_legais

            base_calculo = max(0.0, rend_trib_pf - deducao_aplicada)
            imposto_tabela, aliq_marginal = calcular_imposto_progressivo(base_calculo, faixas)

            redutor = 0.0
            if bool(regra["usa_redutor_novo"]) and imposto_tabela > 0:
                lim_isencao = float(regra["redutor_isencao_ate"])
                lim_parcial = float(regra["redutor_parcial_ate"])
                if rend_trib_pf <= lim_isencao:
                    redutor = min(imposto_tabela, float(regra["redutor_maximo"]))
                elif rend_trib_pf <= lim_parcial:
                    calc_red = float(regra["redutor_coef_a"]) - (float(regra["redutor_coef_b"]) * rend_trib_pf)
                    redutor = max(0.0, min(imposto_tabela, round(calc_red, 2)))

            darf_competencia = round(max(0.0, imposto_tabela - redutor), 2)
            regra_nome = regra["nome"]
        else:
            regime_usado = "Isento / Sem PF"
            deducao_aplicada = 0.0
            base_calculo = 0.0
            imposto_tabela = 0.0
            aliq_marginal = 0.0
            redutor = 0.0
            darf_competencia = 0.0
            regra_nome = regra["nome"] if regra else "-"

        acumulado_anterior = round(acumulado_menor_10, 2)
        total_devido_mes = round(darf_competencia + acumulado_anterior, 2)
        if 0 < total_devido_mes < 10.00:
            darf_a_emitir = 0.0
            acumulado_menor_10 = total_devido_mes
        else:
            darf_a_emitir = total_devido_mes
            acumulado_menor_10 = 0.0

        todos_pf_pagos = len(itens_pf) > 0 and all(bool(l["darf_pago"]) for l in itens_pf)
        if darf_a_emitir == 0:
            status_darf = "Dispensado / Acum." if total_devido_mes > 0 else "Isento / R$ 0"
        else:
            status_darf = "Pago" if todos_pf_pagos else "Pendente"

        linhas.append(
            {
                "Mês_Num": mes,
                "Mês": MESES_PT[mes],
                "Vencimento_DARF": ultimo_dia_util_mes_seguinte(ano, mes).strftime("%d/%m/%Y"),
                "Bruto_PF": round(bruto_pf, 2),
                "Taxa_Admin_PF": round(taxa_admin_pf, 2),
                "Outras_Excl_PF": round(outras_excl_pf, 2),
                "Rend_Trib_PF": round(rend_trib_pf, 2),
                "Regime_Mensal": regime_usado,
                "Deducao_Aplicada": round(deducao_aplicada, 2),
                "Base_Calculo_PF": round(base_calculo, 2),
                "Aliq_Marginal": aliq_marginal,
                "Imposto_Tabela": round(imposto_tabela, 2),
                "Redutor_Lei": round(redutor, 2),
                "DARF_Competencia": darf_competencia,
                "Acum_Anterior": acumulado_anterior,
                "DARF_a_Emitir": round(darf_a_emitir, 2),
                "Status_DARF": status_darf,
                "Bruto_PJ": round(bruto_pj, 2),
                "Taxa_Admin_PJ": round(taxa_admin_pj, 2),
                "Outras_Excl_PJ": round(outras_excl_pj, 2),
                "Rend_Trib_PJ": round(rend_trib_pj, 2),
                "IRRF_PJ": round(irrf_pj, 2),
                "Regra_Aplicada": regra_nome,
            }
        )

    return pd.DataFrame(linhas)


def calcular_projecao_irpf_anual(
    df_mensal: pd.DataFrame,
    regra_anual: Dict[str, Any],
    param_usuario: Dict[str, Any],
) -> Dict[str, Any]:
    rend_aluguel_pf = float(df_mensal["Rend_Trib_PF"].sum())
    rend_aluguel_pj = float(df_mensal["Rend_Trib_PJ"].sum())
    outras_rendas = float(param_usuario.get("outras_rendas_tributaveis", 0.0))
    rend_total_tributavel = round(rend_aluguel_pf + rend_aluguel_pj + outras_rendas, 2)

    total_darf_pf = round(float(df_mensal["DARF_a_Emitir"].sum()), 2)
    total_irrf_pj = round(float(df_mensal["IRRF_PJ"].sum()), 2)
    outro_irrf = round(float(param_usuario.get("outro_irrf_retido", 0.0)), 2)
    total_ja_pago = round(total_darf_pf + total_irrf_pj + outro_irrf, 2)

    faixas_anuais = json.loads(regra_anual["faixas_json"])

    def _aplicar_redutor_anual(imposto_bruto: float, rend_total: float) -> float:
        if not bool(regra_anual["usa_redutor_novo"]) or imposto_bruto <= 0:
            return 0.0
        lim_isen = float(regra_anual["redutor_isencao_ate"])
        lim_parc = float(regra_anual["redutor_parcial_ate"])
        if rend_total <= lim_isen:
            return min(imposto_bruto, float(regra_anual["redutor_maximo"]))
        if rend_total <= lim_parc:
            calc = float(regra_anual["redutor_coef_a"]) - (float(regra_anual["redutor_coef_b"]) * rend_total)
            return max(0.0, min(imposto_bruto, round(calc, 2)))
        return 0.0

    # 1) DECLARAÇÃO SIMPLIFICADA (Desconto de 20% limitado ao teto)
    pct_simp = float(regra_anual["desconto_simplificado_pct"]) / 100.0
    teto_simp = float(regra_anual["desconto_simplificado_teto"])
    desconto_simp = round(min(rend_total_tributavel * pct_simp, teto_simp), 2)
    base_simp = max(0.0, round(rend_total_tributavel - desconto_simp, 2))
    imp_tabela_simp, aliq_simp = calcular_imposto_progressivo(base_simp, faixas_anuais)
    redutor_simp = _aplicar_redutor_anual(imp_tabela_simp, rend_total_tributavel)
    imp_devido_simp = round(max(0.0, imp_tabela_simp - redutor_simp), 2)
    saldo_simp = round(imp_devido_simp - total_ja_pago, 2)

    # 2) DECLARAÇÃO COMPLETA (Deduções legais)
    num_dep = int(param_usuario.get("num_dependentes_anual", 0))
    ded_dep = num_dep * float(regra_anual["deducao_dependente_anual"])
    outras_ded = float(param_usuario.get("outras_deducoes_completa", 0.0))
    total_ded_completa = round(ded_dep + outras_ded, 2)
    base_comp = max(0.0, round(rend_total_tributavel - total_ded_completa, 2))
    imp_tabela_comp, aliq_comp = calcular_imposto_progressivo(base_comp, faixas_anuais)
    redutor_comp = _aplicar_redutor_anual(imp_tabela_comp, rend_total_tributavel)
    imp_devido_comp = round(max(0.0, imp_tabela_comp - redutor_comp), 2)
    saldo_comp = round(imp_devido_comp - total_ja_pago, 2)

    melhor_modelo = "Simplificada" if imp_devido_simp <= imp_devido_comp else "Completa"

    return {
        "rend_aluguel_pf": round(rend_aluguel_pf, 2),
        "rend_aluguel_pj": round(rend_aluguel_pj, 2),
        "outras_rendas": round(outras_rendas, 2),
        "rend_total_tributavel": rend_total_tributavel,
        "total_darf_pf": total_darf_pf,
        "total_irrf_pj": total_irrf_pj,
        "outro_irrf": outro_irrf,
        "total_ja_pago": total_ja_pago,
        "simplificada": {
            "desconto": desconto_simp,
            "base_calculo": base_simp,
            "aliq_marginal": aliq_simp,
            "imposto_tabela": imp_tabela_simp,
            "redutor": redutor_simp,
            "imposto_devido": imp_devido_simp,
            "saldo": saldo_simp,
        },
        "completa": {
            "desconto": total_ded_completa,
            "base_calculo": base_comp,
            "aliq_marginal": aliq_comp,
            "imposto_tabela": imp_tabela_comp,
            "redutor": redutor_comp,
            "imposto_devido": imp_devido_comp,
            "saldo": saldo_comp,
        },
        "melhor_modelo": melhor_modelo,
    }


# ==============================================================================
# GERADOR DE RELATÓRIO PDF EM FORMATO A4
# ==============================================================================
def _pdf_safe(texto: Any) -> str:
    return str(texto).encode("latin-1", "replace").decode("latin-1")


class RelatorioPDF(FPDF):
    def __init__(self, ano: int):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.ano = ano
        self.set_auto_page_break(auto=True, margin=15)

    def header(self):
        self.set_fill_color(24, 44, 72)
        self.rect(0, 0, 210, 24, "F")
        self.set_text_color(255, 255, 255)
        self.set_font("Helvetica", "B", 13)
        self.set_xy(10, 6)
        self.cell(
            190,
            6,
            _pdf_safe(f"RELATORIO DE DARF MENSAL E PROJECAO IRPF - ANO-CALENDARIO {self.ano}"),
            ln=1,
        )
        self.set_font("Helvetica", "", 8.5)
        self.set_x(10)
        agora = dt.datetime.now().strftime("%d/%m/%Y %H:%M")
        self.cell(
            190,
            5,
            _pdf_safe(
                f"Alugueis Pessoa Fisica & Juridica | Exclusao de Taxa de Administradora | Emitido em {agora}"
            ),
            ln=1,
        )
        self.set_text_color(0, 0, 0)
        self.ln(6)

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "I", 7.5)
        self.set_text_color(100, 100, 100)
        self.cell(
            145,
            5,
            _pdf_safe("Relatorio auxiliar de controle tributario. Confira sempre as aliquotas oficiais da Receita Federal."),
            align="L",
        )
        self.cell(45, 5, _pdf_safe(f"Pagina {self.page_no()}/{{nb}}"), align="R")


def gerar_pdf_a4(
    ano: int,
    df_mensal: pd.DataFrame,
    projecao: Dict[str, Any],
    lancamentos: List[Dict[str, Any]],
) -> bytes:
    pdf = RelatorioPDF(ano)
    pdf.alias_nb_pages()
    pdf.add_page()

    # 1. RESUMO EXECUTIVO
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(24, 44, 72)
    pdf.cell(190, 7, _pdf_safe("1. Resumo Consolidado do Exercicio"), ln=1)
    pdf.set_text_color(0, 0, 0)

    total_bruto = float(df_mensal["Bruto_PF"].sum() + df_mensal["Bruto_PJ"].sum())
    total_admin = float(df_mensal["Taxa_Admin_PF"].sum() + df_mensal["Taxa_Admin_PJ"].sum())
    total_excl = float(df_mensal["Outras_Excl_PF"].sum() + df_mensal["Outras_Excl_PJ"].sum())
    total_liq_aluguel = total_bruto - total_admin - total_excl

    kpis = [
        ("Aluguel Bruto Total (PF + PJ)", brl(total_bruto)),
        ("Total Retido pela Administradora", brl(total_admin)),
        ("Outras Exclusoes (IPTU/Cond.)", brl(total_excl)),
        ("Rendimento Tributavel de Alugueis", brl(total_liq_aluguel)),
        ("Total DARF Carne-Leao (PF - Cod. 0190)", brl(projecao["total_darf_pf"])),
        ("Total IRRF Retido na Fonte (PJ)", brl(projecao["total_irrf_pj"])),
    ]

    pdf.set_font("Helvetica", "", 9)
    for i in range(0, len(kpis), 2):
        rot1, val1 = kpis[i]
        rot2, val2 = kpis[i + 1]
        pdf.set_fill_color(245, 247, 250)
        pdf.cell(60, 7, _pdf_safe(f" {rot1}:"), border=1, fill=True)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(35, 7, _pdf_safe(f"{val1} "), border=1, align="R")
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(60, 7, _pdf_safe(f" {rot2}:"), border=1, fill=True)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(35, 7, _pdf_safe(f"{val2} "), border=1, align="R")
        pdf.set_font("Helvetica", "", 9)
        pdf.ln(7)

    pdf.ln(5)

    # 2. TABELA MENSAL DE DARF E RECEBIMENTOS
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(24, 44, 72)
    pdf.cell(190, 7, _pdf_safe(f"2. Apuracao Mensal - DARF Carne-Leao e Retencoes ({ano})"), ln=1)
    pdf.set_text_color(0, 0, 0)

    colunas = [
        ("Mes", 18, "L"),
        ("Bruto PF", 22, "R"),
        ("Admin PF", 20, "R"),
        ("Base PF", 22, "R"),
        ("DARF Mes", 21, "R"),
        ("DARF Emit.", 21, "R"),
        ("Vencimento", 20, "C"),
        ("Trib. PJ", 23, "R"),
        ("IRRF PJ", 23, "R"),
    ]

    pdf.set_fill_color(24, 44, 72)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 7.8)
    for nome, larg, align in colunas:
        pdf.cell(larg, 7, _pdf_safe(nome), border=1, align=align, fill=True)
    pdf.ln(7)

    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", "", 7.8)
    for idx, row in df_mensal.iterrows():
        fill = idx % 2 == 1
        pdf.set_fill_color(248, 249, 252)
        vals = [
            row["Mês"][:3] + f"/{str(ano)[-2:]}",
            brl(row["Bruto_PF"]),
            brl(row["Taxa_Admin_PF"]),
            brl(row["Base_Calculo_PF"]),
            brl(row["DARF_Competencia"]),
            brl(row["DARF_a_Emitir"]),
            row["Vencimento_DARF"],
            brl(row["Rend_Trib_PJ"]),
            brl(row["IRRF_PJ"]),
        ]
        for (_, larg, align), v in zip(colunas, vals):
            pdf.cell(larg, 6.2, _pdf_safe(v), border=1, align=align, fill=fill)
        pdf.ln(6.2)

    pdf.set_font("Helvetica", "B", 7.8)
    pdf.set_fill_color(230, 236, 245)
    totais = [
        "TOTAL",
        brl(df_mensal["Bruto_PF"].sum()),
        brl(df_mensal["Taxa_Admin_PF"].sum()),
        brl(df_mensal["Base_Calculo_PF"].sum()),
        brl(df_mensal["DARF_Competencia"].sum()),
        brl(df_mensal["DARF_a_Emitir"].sum()),
        "-",
        brl(df_mensal["Rend_Trib_PJ"].sum()),
        brl(df_mensal["IRRF_PJ"].sum()),
    ]
    for (_, larg, align), v in zip(colunas, totais):
        pdf.cell(larg, 6.8, _pdf_safe(v), border=1, align=align, fill=True)
    pdf.ln(11)

    # 3. PROJEÇÃO DO IRPF ANUAL (EXERCÍCIO SEGUINTE)
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(24, 44, 72)
    pdf.cell(
        190,
        7,
        _pdf_safe(f"3. Projecao da Declaracao Anual - DIRPF {ano + 1} (Ajuste Simplificado vs. Completo)"),
        ln=1,
    )
    pdf.set_text_color(0, 0, 0)

    simp = projecao["simplificada"]
    comp = projecao["completa"]

    def _rotulo_saldo(s: float) -> str:
        if s > 0:
            return f"A PAGAR: {brl(s)}"
        if s < 0:
            return f"A RESTITUIR: {brl(abs(s))}"
        return "ZERADO (R$ 0,00)"

    cab_ir = [("Item da Declaracao Anual", 90, "L"), ("Modelo Simplificado", 50, "R"), ("Modelo Completo", 50, "R")]
    pdf.set_fill_color(24, 44, 72)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 8.5)
    for nome, larg, align in cab_ir:
        pdf.cell(larg, 7, _pdf_safe(nome), border=1, align=align, fill=True)
    pdf.ln(7)

    linhas_ir = [
        ("Rendimento Tributavel Total (PF + PJ + Outros)", brl(projecao["rend_total_tributavel"]), brl(projecao["rend_total_tributavel"])),
        ("Desconto Simplificado (20% lim. teto) / Deducoes Legais", brl(simp["desconto"]), brl(comp["desconto"])),
        ("Base de Calculo Anual", brl(simp["base_calculo"]), brl(comp["base_calculo"])),
        ("Imposto pela Tabela Progressiva Anual", brl(simp["imposto_tabela"]), brl(comp["imposto_tabela"])),
        ("Redutor da Nova Lei (Isencao / Transicao)", f"- {brl(simp['redutor'])}", f"- {brl(comp['redutor'])}"),
        ("Imposto de Renda Devido no Exercicio", brl(simp["imposto_devido"]), brl(comp["imposto_devido"])),
        ("Imposto Ja Pago (DARFs PF + IRRF PJ + Outros)", f"- {brl(projecao['total_ja_pago'])}", f"- {brl(projecao['total_ja_pago'])}"),
        ("RESULTADO PROJETADO NA DIRPF", _rotulo_saldo(simp["saldo"]), _rotulo_saldo(comp["saldo"])),
    ]

    pdf.set_text_color(0, 0, 0)
    for idx, (item, v_simp, v_comp) in enumerate(linhas_ir):
        is_last = idx == len(linhas_ir) - 1
        pdf.set_font("Helvetica", "B" if is_last else "", 8.5)
        pdf.set_fill_color(230, 236, 245) if is_last else pdf.set_fill_color(248, 249, 252)
        fill = is_last or (idx % 2 == 1)
        pdf.cell(90, 6.8, _pdf_safe(f" {item}"), border=1, align="L", fill=fill)
        pdf.cell(50, 6.8, _pdf_safe(f"{v_simp} "), border=1, align="R", fill=fill)
        pdf.cell(50, 6.8, _pdf_safe(f"{v_comp} "), border=1, align="R", fill=fill)
        pdf.ln(6.8)

    # 4. DETALHAMENTO POR LANÇAMENTO
    lanc_ano = [l for l in lancamentos if int(l["ano"]) == ano]
    if lanc_ano:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(24, 44, 72)
        pdf.cell(190, 7, _pdf_safe(f"4. Extrato Detalhado de Recebimentos e Retencoes da Administradora ({ano})"), ln=1)
        pdf.set_text_color(0, 0, 0)

        cols_ext = [
            ("Data", 20, "C"),
            ("Imovel / Descricao", 42, "L"),
            ("Tipo", 12, "C"),
            ("Administradora", 30, "L"),
            ("Bruto", 22, "R"),
            ("Ret. Admin", 22, "R"),
            ("Repasse Liq.", 22, "R"),
            ("IRRF PJ", 20, "R"),
        ]
        pdf.set_fill_color(24, 44, 72)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 7.6)
        for nome, larg, align in cols_ext:
            pdf.cell(larg, 6.8, _pdf_safe(nome), border=1, align=align, fill=True)
        pdf.ln(6.8)

        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "", 7.5)
        for idx, l in enumerate(lanc_ano):
            fill = idx % 2 == 1
            pdf.set_fill_color(248, 249, 252)
            repasse = float(l["valor_bruto"]) - float(l["taxa_administradora"]) - float(l["outras_exclusoes"]) - float(l["irrf_retido_pj"])
            data_str = l["data_recebimento"].strftime("%d/%m/%Y") if isinstance(l["data_recebimento"], dt.date) else str(l["data_recebimento"])
            vals = [
                data_str,
                str(l["imovel"])[:24],
                l["tipo_inquilino"],
                str(l["administradora"] or "-")[:18],
                brl(l["valor_bruto"]),
                brl(l["taxa_administradora"]),
                brl(repasse),
                brl(l["irrf_retido_pj"]),
            ]
            for (_, larg, align), v in zip(cols_ext, vals):
                pdf.cell(larg, 6.0, _pdf_safe(v), border=1, align=align, fill=fill)
            pdf.ln(6.0)

    return bytes(pdf.output())


# ==============================================================================
# INTERFACE PRINCIPAL
# ==============================================================================
def main():
    if not verificar_login():
        st.stop()

    st.session_state.setdefault("lanc_form_ver", 0)

    try:
        inicializar_banco()
    except Exception as exc:
        st.error(f"Erro ao conectar ou inicializar o banco Neon PostgreSQL: {exc}")
        st.stop()

    # Carrega dados globais
    regras_mensais = run_query("SELECT * FROM regras_mensais ORDER BY vigencia_inicio ASC")
    regras_anuais = run_query("SELECT * FROM regras_anuais ORDER BY ano_calendario ASC")
    imoveis = run_query("SELECT * FROM imoveis_admin ORDER BY nome_imovel ASC")
    lancamentos = run_query("SELECT * FROM lancamentos_aluguel ORDER BY data_recebimento DESC, id DESC")

    # Sidebar
    with st.sidebar:
        st.title("🏠 DARF & IRPF Aluguéis")
        anos_disponiveis = sorted(
            list({r["ano_calendario"] for r in regras_anuais} | {2026, 2027, 2028} | {int(l["ano"]) for l in lancamentos})
        )
        idx_padrao = anos_disponiveis.index(2026) if 2026 in anos_disponiveis else 0
        ano_selecionado = st.selectbox("Ano-Calendário", anos_disponiveis, index=idx_padrao)
        st.info(f"Projeção anual exibida para a **DIRPF {ano_selecionado + 1}** (referente aos ganhos de {ano_selecionado}).")

        st.divider()
        if st.button("Sair (Logout)", use_container_width=True):
            st.session_state["autenticado"] = False
            st.rerun()

    regra_anual_atual = next((r for r in regras_anuais if int(r["ano_calendario"]) == ano_selecionado), None)
    if not regra_anual_atual and regras_anuais:
        regra_anual_atual = regras_anuais[-1]

    param_rows = run_query(
        "SELECT * FROM parametros_anuais_usuario WHERE ano_calendario = %s", (ano_selecionado,)
    )
    param_usuario = (
        param_rows[0]
        if param_rows
        else {
            "ano_calendario": ano_selecionado,
            "outras_rendas_tributaveis": 0.0,
            "outro_irrf_retido": 0.0,
            "outras_deducoes_completa": 0.0,
            "num_dependentes_anual": 0,
        }
    )

    df_mensal = calcular_darf_anual_mes_a_mes(lancamentos, regras_mensais, ano_selecionado)
    projecao_anual = calcular_projecao_irpf_anual(df_mensal, regra_anual_atual, param_usuario)

    abas = st.tabs(
        [
            "📥 Lançamentos (PF e PJ)",
            "🏢 Administradora & Retenções",
            "🧮 DARF Mensal (Carnê-Leão)",
            "📊 Projeção IRPF Anual",
            "⚙️ Alíquotas & Leis",
            "📄 Relatório PDF (A4)",
        ]
    )

    # ==========================================================================
    # ABA 1: LANÇAMENTOS (PF E PJ)
    # ==========================================================================
    with abas[0]:
        st.subheader(f"Registro de Aluguéis Recebidos — {ano_selecionado}")
        st.caption(
            "Lance cada recebimento mensal. Para inquilinos **PF**, o valor entra no DARF Carnê-Leão. "
            "Para inquilinos **PJ**, informe o IRRF retido na fonte (se houver) para abatimento na DIRPF anual. "
            "Um mesmo imóvel pode mudar de **PJ para PF** (ou vice-versa) em qualquer mês do ano."
        )

        msg_ok = st.session_state.pop("msg_lanc_ok", None)
        if msg_ok:
            st.success(msg_ok)

        opcoes_imoveis = ["(Digitar manualmente)"] + [i["nome_imovel"] for i in imoveis]
        sel_col1, sel_col2 = st.columns([2.2, 1.0])
        imovel_sel = sel_col1.selectbox(
            "Selecionar imóvel cadastrado (preenche administradora, taxa e tipo atuais)",
            opcoes_imoveis,
        )
        modo_taxa = sel_col2.radio("Taxa Administradora em:", ["% do Bruto", "R$ (Valor fixo)"], horizontal=True)

        imovel_default = ""
        admin_default = ""
        taxa_pct_default = 0.0
        tipo_default = "PF"
        if imovel_sel != "(Digitar manualmente)":
            obj = next(i for i in imoveis if i["nome_imovel"] == imovel_sel)
            imovel_default = obj["nome_imovel"]
            admin_default = obj["administradora"] or ""
            taxa_pct_default = float(obj["taxa_padrao_pct"] or 0.0)
            tipo_default = obj["tipo_inquilino_padrao"] if obj["tipo_inquilino_padrao"] in ("PF", "PJ") else "PF"

        ver = st.session_state["lanc_form_ver"]
        k_suf = f"{ver}_{imovel_sel}_{admin_default}_{taxa_pct_default}_{tipo_default}_{modo_taxa}"

        with st.form("form_novo_lancamento", clear_on_submit=False):
            c1, c2, c3, c4 = st.columns([1.2, 2.0, 1.4, 0.9])
            data_rec = c1.date_input(
                "Data do recebimento",
                value=dt.date(ano_selecionado, dt.date.today().month, min(dt.date.today().day, 28)),
                format="DD/MM/YYYY",
                key=f"dt_{ver}",
            )
            imovel_txt = c2.text_input(
                "Imóvel / Identificação",
                value=imovel_default,
                placeholder="Ex: Studio Centro",
                key=f"imv_{k_suf}",
            )
            admin_txt = c3.text_input(
                "Administradora",
                value=admin_default,
                placeholder="Ex: Housi / Imobiliária X",
                key=f"adm_{k_suf}",
            )
            tipo_inq = c4.selectbox(
                "Inquilino (deste mês)",
                ["PF", "PJ"],
                index=0 if tipo_default == "PF" else 1,
                key=f"tipo_{k_suf}",
                help="Você pode trocar livremente entre PF e PJ neste mês caso o inquilino tenha mudado.",
            )

            v1, v2, v3 = st.columns(3)
            valor_bruto = v1.number_input("Aluguel Bruto (R$)", min_value=0.0, step=50.0, format="%.2f", key=f"bruto_{ver}")
            rotulo_taxa = "Taxa Retida pela Administradora (%)" if modo_taxa == "% do Bruto" else "Valor Retido pela Administradora (R$)"
            taxa_input = v2.number_input(
                rotulo_taxa,
                min_value=0.0,
                value=taxa_pct_default if modo_taxa == "% do Bruto" else 0.0,
                step=1.0,
                format="%.2f",
                key=f"taxa_{k_suf}",
            )
            outras_excl = v3.number_input(
                "Outras Exclusões (IPTU/Cond. repassados) R$", min_value=0.0, step=10.0, format="%.2f", key=f"excl_{ver}"
            )

            d1, d2, d3, d4 = st.columns([1.3, 1.3, 1.0, 1.4])
            irrf_pj = d1.number_input(
                "IRRF Retido pela PJ (R$)",
                min_value=0.0,
                step=10.0,
                format="%.2f",
                key=f"irrf_{ver}",
                help="Preencha apenas se o inquilino for Pessoa Jurídica e tiver retido imposto na fonte.",
            )
            outras_ded_legais = d2.number_input(
                "Outras Deduções Legais Mensais (INSS/Pensão) R$", min_value=0.0, step=10.0, format="%.2f", key=f"ded_{ver}"
            )
            num_dep = d3.number_input("Dependentes (mês)", min_value=0, max_value=20, step=1, value=0, key=f"dep_{ver}")
            darf_pago = d4.checkbox("DARF deste mês já pago?", key=f"pago_{ver}")

            obs = st.text_input("Observação (opcional)", placeholder="Ex: Referente aluguel mensal + repasse líquido", key=f"obs_{ver}")
            salvar = st.form_submit_button("💾 Salvar Lançamento", use_container_width=True)

            if salvar:
                if not imovel_txt.strip():
                    st.error("Informe o nome/identificação do imóvel.")
                elif valor_bruto <= 0:
                    st.error("O valor bruto do aluguel deve ser maior que zero.")
                else:
                    taxa_calc = round(valor_bruto * (taxa_input / 100.0), 2) if modo_taxa == "% do Bruto" else round(taxa_input, 2)
                    run_exec(
                        """
                        INSERT INTO lancamentos_aluguel (
                            data_recebimento, ano, mes, imovel, administradora,
                            tipo_inquilino, valor_bruto, taxa_administradora,
                            outras_exclusoes, irrf_retido_pj, outras_deducoes_legais,
                            num_dependentes, darf_pago, observacao
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            data_rec,
                            data_rec.year,
                            data_rec.month,
                            imovel_txt.strip(),
                            admin_txt.strip(),
                            tipo_inq,
                            round(valor_bruto, 2),
                            taxa_calc,
                            round(outras_excl, 2),
                            round(irrf_pj, 2) if tipo_inq == "PJ" else 0.0,
                            round(outras_ded_legais, 2),
                            int(num_dep),
                            bool(darf_pago),
                            obs.strip(),
                        ),
                    )
                    st.session_state["lanc_form_ver"] += 1
                    st.session_state["msg_lanc_ok"] = (
                        f"Lançamento ({tipo_inq}) salvo! Retenção da administradora: {brl(taxa_calc)} | "
                        f"Base tributável do aluguel: {brl(max(0.0, valor_bruto - taxa_calc - outras_excl))}."
                    )
                    st.rerun()

        st.divider()
        st.markdown(f"#### Histórico de Lançamentos ({ano_selecionado})")
        lanc_ano = [l for l in lancamentos if int(l["ano"]) == ano_selecionado]
        if not lanc_ano:
            st.info(f"Nenhum lançamento registrado para {ano_selecionado}.")
        else:
            df_l = pd.DataFrame(lanc_ano)
            df_l["Base_Aluguel"] = (
                df_l["valor_bruto"].astype(float)
                - df_l["taxa_administradora"].astype(float)
                - df_l["outras_exclusoes"].astype(float)
            ).clip(lower=0.0)
            df_l["Repasse_Liquido"] = df_l["Base_Aluguel"] - df_l["irrf_retido_pj"].astype(float)

            st.dataframe(
                df_l[
                    [
                        "id",
                        "data_recebimento",
                        "imovel",
                        "administradora",
                        "tipo_inquilino",
                        "valor_bruto",
                        "taxa_administradora",
                        "outras_exclusoes",
                        "Base_Aluguel",
                        "irrf_retido_pj",
                        "Repasse_Liquido",
                        "darf_pago",
                    ]
                ].rename(
                    columns={
                        "id": "ID",
                        "data_recebimento": "Data",
                        "imovel": "Imóvel",
                        "administradora": "Administradora",
                        "tipo_inquilino": "Tipo",
                        "valor_bruto": "Bruto (R$)",
                        "taxa_administradora": "Ret. Admin (R$)",
                        "outras_exclusoes": "Outras Excl. (R$)",
                        "Base_Aluguel": "Base Trib. (R$)",
                        "irrf_retido_pj": "IRRF PJ (R$)",
                        "Repasse_Liquido": "Repasse Líq. (R$)",
                        "darf_pago": "DARF Pago",
                    }
                ),
                use_container_width=True,
                hide_index=True,
            )

            col_del1, col_del2, col_del3 = st.columns([1.2, 1.2, 2.0])
            id_acao = col_del1.selectbox("Selecionar ID para ação", [int(l["id"]) for l in lanc_ano])
            if col_del2.button("Alternar status DARF Pago", use_container_width=True):
                item_alvo = next(l for l in lanc_ano if int(l["id"]) == id_acao)
                run_exec(
                    "UPDATE lancamentos_aluguel SET darf_pago = %s WHERE id = %s",
                    (not bool(item_alvo["darf_pago"]), id_acao),
                )
                st.rerun()
            if col_del3.button("🗑️ Excluir Lançamento Selecionado", type="secondary"):
                run_exec("DELETE FROM lancamentos_aluguel WHERE id = %s", (id_acao,))
                st.warning(f"Lançamento ID {id_acao} excluído.")
                st.rerun()

    # ==========================================================================
    # ABA 2: ADMINISTRADORA & RETENÇÕES ANTES DO REPASSE
    # ==========================================================================
    with abas[1]:
        st.subheader("Controle da Administradora Imobiliária & Imóveis Cadastrados")
        st.caption(
            "Edite diretamente qualquer imóvel, taxa ou tipo (**PF / PJ**) na tabela abaixo. "
            "Alterações no cadastro passam a valer para os **próximos lançamentos**, preservando o histórico de meses anteriores "
            "caso um imóvel mude de PJ para PF (ou vice-versa) no meio do ano fiscal."
        )

        msg_adm = st.session_state.pop("msg_admin_ok", None)
        if msg_adm:
            st.success(msg_adm)

        # 1) TABELA EDITÁVEL DE IMÓVEIS CADASTRADOS (LARGURA TOTAL)
        st.markdown("#### Imóveis Cadastrados (Edição Direta)")
        if not imoveis:
            st.info("Nenhum imóvel cadastrado ainda. Use o formulário abaixo para adicionar o primeiro.")
        else:
            df_imv = pd.DataFrame(imoveis)[
                ["id", "nome_imovel", "administradora", "taxa_padrao_pct", "tipo_inquilino_padrao"]
            ].copy()
            df_imv["taxa_padrao_pct"] = df_imv["taxa_padrao_pct"].astype(float)
            df_imv["tipo_inquilino_padrao"] = df_imv["tipo_inquilino_padrao"].apply(
                lambda x: x if x in ("PF", "PJ") else "PF"
            )
            df_imv["excluir"] = False

            mapa_nomes_originais = {int(i["id"]): str(i["nome_imovel"]) for i in imoveis}

            imoveis_editados = st.data_editor(
                df_imv,
                use_container_width=True,
                hide_index=True,
                disabled=["id"],
                key="editor_imoveis_cadastrados",
                column_config={
                    "id": st.column_config.NumberColumn("ID", width="small"),
                    "nome_imovel": st.column_config.TextColumn("Imóvel", width="large", required=True),
                    "administradora": st.column_config.TextColumn("Administradora", width="medium"),
                    "taxa_padrao_pct": st.column_config.NumberColumn(
                        "Taxa (%)",
                        min_value=0.0,
                        max_value=100.0,
                        step=0.5,
                        format="%.2f%%",
                        width="small",
                    ),
                    "tipo_inquilino_padrao": st.column_config.SelectboxColumn(
                        "Tipo Atual",
                        options=["PF", "PJ"],
                        required=True,
                        width="small",
                        help="Tipo de inquilino vigente para os novos lançamentos (PF ou PJ).",
                    ),
                    "excluir": st.column_config.CheckboxColumn("Excluir?", width="small"),
                },
            )

            if st.button("💾 Salvar Alterações na Tabela de Imóveis", use_container_width=True):
                linhas_ativas = imoveis_editados[~imoveis_editados["excluir"].astype(bool)]
                nomes_limpos = [str(n or "").strip() for n in linhas_ativas["nome_imovel"]]
                if any(not n for n in nomes_limpos):
                    st.error("O nome do imóvel não pode ficar vazio.")
                elif len(nomes_limpos) != len(set(nomes_limpos)):
                    st.error("Existem nomes de imóveis duplicados na tabela. Cada imóvel precisa de um nome único.")
                else:
                    try:
                        excluidos = 0
                        atualizados = 0
                        for _, row in imoveis_editados.iterrows():
                            imv_id = int(row["id"])
                            if bool(row["excluir"]):
                                run_exec("DELETE FROM imoveis_admin WHERE id = %s", (imv_id,))
                                excluidos += 1
                            else:
                                novo_nome = str(row["nome_imovel"]).strip()
                                nova_adm = str(row["administradora"] or "").strip()
                                nova_taxa = round(float(row["taxa_padrao_pct"] or 0.0), 2)
                                novo_tipo = str(row["tipo_inquilino_padrao"]).strip()
                                if novo_tipo not in ("PF", "PJ"):
                                    novo_tipo = "PF"

                                run_exec(
                                    """
                                    UPDATE imoveis_admin
                                    SET nome_imovel = %s,
                                        administradora = %s,
                                        taxa_padrao_pct = %s,
                                        tipo_inquilino_padrao = %s
                                    WHERE id = %s
                                    """,
                                    (novo_nome, nova_adm, nova_taxa, novo_tipo, imv_id),
                                )
                                # Mantém o nome sincronizado nos lançamentos já registrados se o imóvel foi renomeado
                                nome_antigo = mapa_nomes_originais.get(imv_id)
                                if nome_antigo and nome_antigo != novo_nome:
                                    run_exec(
                                        "UPDATE lancamentos_aluguel SET imovel = %s WHERE imovel = %s",
                                        (novo_nome, nome_antigo),
                                    )
                                atualizados += 1

                        st.session_state["msg_admin_ok"] = (
                            f"Tabela de imóveis salva ({atualizados} atualizado(s), {excluidos} excluído(s)). "
                            "O histórico anterior de lançamentos PF/PJ foi preservado."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Erro ao salvar alterações nos imóveis: {exc}")

        # 2) CADASTRAR NOVO IMÓVEL + FERRAMENTA DE TRANSIÇÃO NO MEIO DO ANO
        col_exp1, col_exp2 = st.columns(2)
        with col_exp1:
            with st.expander("➕ Cadastrar Novo Imóvel e Administradora", expanded=not bool(imoveis)):
                with st.form("form_imovel", clear_on_submit=True):
                    nome_imv = st.text_input("Nome do Imóvel", placeholder="Ex: Studio Copacabana (1/3)")
                    nome_adm = st.text_input("Nome da Administradora", placeholder="Ex: Housi / Pintas")
                    c_tx, c_tp = st.columns(2)
                    taxa_pad = c_tx.number_input("Taxa de Administração Padrão (%)", min_value=0.0, max_value=100.0, step=0.5, format="%.2f")
                    tipo_pad = c_tp.selectbox("Perfil Atual do Inquilino", ["PF", "PJ"])
                    btn_imv = st.form_submit_button("Cadastrar Imóvel", use_container_width=True)
                    if btn_imv:
                        if not nome_imv.strip():
                            st.error("Informe o nome do imóvel.")
                        else:
                            run_exec(
                                """
                                INSERT INTO imoveis_admin (nome_imovel, administradora, taxa_padrao_pct, tipo_inquilino_padrao)
                                VALUES (%s, %s, %s, %s)
                                ON CONFLICT (nome_imovel) DO UPDATE SET
                                    administradora = EXCLUDED.administradora,
                                    taxa_padrao_pct = EXCLUDED.taxa_padrao_pct,
                                    tipo_inquilino_padrao = EXCLUDED.tipo_inquilino_padrao
                                """,
                                (nome_imv.strip(), nome_adm.strip(), taxa_pad, tipo_pad),
                            )
                            st.session_state["msg_admin_ok"] = f"Imóvel '{nome_imv.strip()}' cadastrado com sucesso."
                            st.rerun()

        with col_exp2:
            with st.expander("🔄 Transição PF ↔ PJ / Taxa a partir de uma data (lançamentos existentes)", expanded=False):
                st.caption(
                    "Use esta opção se você já lançou vários meses de um imóvel e o inquilino trocou de PJ para PF "
                    "(ou vice-versa) no meio do ano. Os meses anteriores à data escolhida ficam intactos."
                )
                nomes_disp = sorted(list({i["nome_imovel"] for i in imoveis} | {l["imovel"] for l in lancamentos}))
                if not nomes_disp:
                    st.info("Cadastre um imóvel primeiro.")
                else:
                    with st.form("form_transicao_meio_ano"):
                        imv_trans = st.selectbox("Imóvel que mudou de inquilino/taxa", nomes_disp)
                        dt_corte = st.date_input(
                            "Aplicar a partir da data (inclusive)",
                            value=dt.date(ano_selecionado, 7, 1),
                            format="DD/MM/YYYY",
                        )
                        ct1, ct2 = st.columns(2)
                        novo_tipo_trans = ct1.selectbox("Novo Tipo a partir desta data", ["PF", "PJ"])
                        recalc_taxa = ct2.checkbox("Recalcular Taxa Admin (%)")
                        nova_taxa_trans = st.number_input(
                            "Nova Taxa (%) (usada se marcar 'Recalcular Taxa')",
                            min_value=0.0,
                            max_value=100.0,
                            value=10.0,
                            step=0.5,
                            format="%.2f",
                        )
                        atualizar_cad = st.checkbox("Atualizar também o cadastro padrão deste imóvel", value=True)
                        if st.form_submit_button("Aplicar Transição a partir da Data", use_container_width=True):
                            if recalc_taxa:
                                run_exec(
                                    """
                                    UPDATE lancamentos_aluguel
                                    SET tipo_inquilino = %s,
                                        taxa_administradora = ROUND(valor_bruto * (%s / 100.0), 2),
                                        irrf_retido_pj = CASE WHEN %s = 'PF' THEN 0.00 ELSE irrf_retido_pj END
                                    WHERE imovel = %s AND data_recebimento >= %s
                                    """,
                                    (novo_tipo_trans, nova_taxa_trans, novo_tipo_trans, imv_trans, dt_corte),
                                )
                            else:
                                run_exec(
                                    """
                                    UPDATE lancamentos_aluguel
                                    SET tipo_inquilino = %s,
                                        irrf_retido_pj = CASE WHEN %s = 'PF' THEN 0.00 ELSE irrf_retido_pj END
                                    WHERE imovel = %s AND data_recebimento >= %s
                                    """,
                                    (novo_tipo_trans, novo_tipo_trans, imv_trans, dt_corte),
                                )

                            if atualizar_cad:
                                if recalc_taxa:
                                    run_exec(
                                        """
                                        UPDATE imoveis_admin
                                        SET tipo_inquilino_padrao = %s, taxa_padrao_pct = %s
                                        WHERE nome_imovel = %s
                                        """,
                                        (novo_tipo_trans, nova_taxa_trans, imv_trans),
                                    )
                                else:
                                    run_exec(
                                        """
                                        UPDATE imoveis_admin
                                        SET tipo_inquilino_padrao = %s
                                        WHERE nome_imovel = %s
                                        """,
                                        (novo_tipo_trans, imv_trans),
                                    )

                            st.session_state["msg_admin_ok"] = (
                                f"Transição aplicada para '{imv_trans}' a partir de {dt_corte.strftime('%d/%m/%Y')} "
                                f"(novo tipo: {novo_tipo_trans}). Lançamentos anteriores foram preservados."
                            )
                            st.rerun()

        st.divider()

        # 3) AJUSTE DIRETO DE RETENÇÕES E TIPO (PF/PJ) NOS LANÇAMENTOS DO ANO
        st.markdown(f"#### Ajuste Direto de Retenções e Tipo (PF/PJ) nos Lançamentos ({ano_selecionado})")
        lanc_ano = [l for l in lancamentos if int(l["ano"]) == ano_selecionado]
        if not lanc_ano:
            st.info("Lance recebimentos na primeira aba para gerenciar ou ajustar as retenções da administradora.")
        else:
            df_adm = pd.DataFrame(lanc_ano)[
                [
                    "id",
                    "data_recebimento",
                    "imovel",
                    "tipo_inquilino",
                    "administradora",
                    "valor_bruto",
                    "taxa_administradora",
                    "outras_exclusoes",
                    "irrf_retido_pj",
                ]
            ].copy()
            df_adm["valor_bruto"] = df_adm["valor_bruto"].astype(float)
            df_adm["taxa_administradora"] = df_adm["taxa_administradora"].astype(float)
            df_adm["outras_exclusoes"] = df_adm["outras_exclusoes"].astype(float)
            df_adm["irrf_retido_pj"] = df_adm["irrf_retido_pj"].astype(float)
            df_adm["pct_retido"] = (
                (df_adm["taxa_administradora"] / df_adm["valor_bruto"].replace(0, 1)) * 100.0
            ).round(2)

            editado = st.data_editor(
                df_adm,
                use_container_width=True,
                hide_index=True,
                disabled=["id", "data_recebimento", "imovel", "pct_retido"],
                key="editor_retencoes_lancamentos",
                column_config={
                    "id": st.column_config.NumberColumn("ID", width="small"),
                    "data_recebimento": "Data",
                    "imovel": st.column_config.TextColumn("Imóvel", width="large"),
                    "tipo_inquilino": st.column_config.SelectboxColumn(
                        "Tipo (PF/PJ)",
                        options=["PF", "PJ"],
                        required=True,
                        width="small",
                    ),
                    "administradora": "Administradora",
                    "valor_bruto": st.column_config.NumberColumn("Bruto (R$)", format="R$ %.2f"),
                    "taxa_administradora": st.column_config.NumberColumn("Retido Admin (R$)", format="R$ %.2f"),
                    "outras_exclusoes": st.column_config.NumberColumn("IPTU/Cond. (R$)", format="R$ %.2f"),
                    "irrf_retido_pj": st.column_config.NumberColumn("IRRF PJ (R$)", format="R$ %.2f"),
                    "pct_retido": st.column_config.NumberColumn("% Efetivo", format="%.2f%%"),
                },
            )

            if st.button("💾 Salvar Alterações de Retenções e Tipo (PF/PJ)", use_container_width=True):
                for _, row in editado.iterrows():
                    tipo_l = str(row["tipo_inquilino"]).strip()
                    if tipo_l not in ("PF", "PJ"):
                        tipo_l = "PF"
                    irrf_val = 0.0 if tipo_l == "PF" else float(row["irrf_retido_pj"] or 0.0)
                    run_exec(
                        """
                        UPDATE lancamentos_aluguel
                        SET tipo_inquilino = %s,
                            administradora = %s,
                            valor_bruto = %s,
                            taxa_administradora = %s,
                            outras_exclusoes = %s,
                            irrf_retido_pj = %s
                        WHERE id = %s
                        """,
                        (
                            tipo_l,
                            str(row["administradora"] or ""),
                            float(row["valor_bruto"] or 0.0),
                            float(row["taxa_administradora"] or 0.0),
                            float(row["outras_exclusoes"] or 0.0),
                            irrf_val,
                            int(row["id"]),
                        ),
                    )
                st.session_state["msg_admin_ok"] = "Retenções e tipos PF/PJ atualizados; DARF e IRPF recalculados."
                st.rerun()

            tot_bruto_adm = df_adm["valor_bruto"].sum()
            tot_ret_adm = df_adm["taxa_administradora"].sum()
            tot_excl_adm = df_adm["outras_exclusoes"].sum()
            m1, m2, m3 = st.columns(3)
            m1.metric("Bruto Recebido", brl(tot_bruto_adm))
            m2.metric("Total Retido p/ Admin", brl(tot_ret_adm), f"{(tot_ret_adm / tot_bruto_adm * 100):.1f}%" if tot_bruto_adm else "0%")
            m3.metric("Base Líquida p/ IR", brl(max(0.0, tot_bruto_adm - tot_ret_adm - tot_excl_adm)))

    # ==========================================================================
    # ABA 3: DARF MENSAL (CARNÊ-LEÃO)
    # ==========================================================================
    with abas[2]:
        st.subheader(f"Apuração Mensal de DARF (Carnê-Leão — Código 0190) — {ano_selecionado}")
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Aluguel Tributável PF (Ano)", brl(df_mensal["Rend_Trib_PF"].sum()))
        k2.metric("Total DARF a Emitir (PF)", brl(df_mensal["DARF_a_Emitir"].sum()))
        k3.metric("Aluguel Tributável PJ (Ano)", brl(df_mensal["Rend_Trib_PJ"].sum()))
        k4.metric("IRRF Retido pela PJ", brl(df_mensal["IRRF_PJ"].sum()))

        st.dataframe(
            df_mensal[
                [
                    "Mês",
                    "Vencimento_DARF",
                    "Bruto_PF",
                    "Taxa_Admin_PF",
                    "Rend_Trib_PF",
                    "Regime_Mensal",
                    "Deducao_Aplicada",
                    "Base_Calculo_PF",
                    "Aliq_Marginal",
                    "Redutor_Lei",
                    "DARF_Competencia",
                    "Acum_Anterior",
                    "DARF_a_Emitir",
                    "Status_DARF",
                ]
            ].rename(
                columns={
                    "Vencimento_DARF": "Vencimento",
                    "Bruto_PF": "Bruto PF",
                    "Taxa_Admin_PF": "Ret. Admin",
                    "Rend_Trib_PF": "Rend. Trib. PF",
                    "Regime_Mensal": "Regime Aplicado",
                    "Deducao_Aplicada": "Desconto/Ded.",
                    "Base_Calculo_PF": "Base Cálculo",
                    "Aliq_Marginal": "Alíq. (%)",
                    "Redutor_Lei": "Redutor Lei",
                    "DARF_Competencia": "DARF Mês",
                    "Acum_Anterior": "Acum. (<R$10)",
                    "DARF_a_Emitir": "DARF a Pagar",
                    "Status_DARF": "Status",
                }
            ),
            use_container_width=True,
            hide_index=True,
        )

        st.caption(
            "Nota: Recebimentos de Pessoa Jurídica não geram DARF Carnê-Leão mensal (a retenção é responsabilidade da PJ), "
            "mas são somados automaticamente na aba **Projeção IRPF Anual**."
        )

    # ==========================================================================
    # ABA 4: PROJEÇÃO IRPF ANUAL (DIRPF)
    # ==========================================================================
    with abas[3]:
        st.subheader(f"Projeção da Declaração Anual — DIRPF {ano_selecionado + 1} (Ano-Calendário {ano_selecionado})")
        st.caption(
            "Consolida aluguéis PF + aluguéis PJ + eventuais outras rendas tributáveis (salário, estágio, pró-labore) "
            "para estimar o imposto complementar a pagar ou a restituir no ajuste anual."
        )

        with st.expander("➕ Informar outras rendas tributáveis e deduções da DIRPF (opcional)", expanded=False):
            with st.form("form_param_anual"):
                p1, p2, p3, p4 = st.columns(4)
                outras_r = p1.number_input(
                    "Outras Rendas Tributáveis Anuais (R$)",
                    min_value=0.0,
                    value=float(param_usuario["outras_rendas_tributaveis"]),
                    step=500.0,
                    format="%.2f",
                )
                outro_ir = p2.number_input(
                    "Outro IRRF já retido no ano (R$)",
                    min_value=0.0,
                    value=float(param_usuario["outro_irrf_retido"]),
                    step=100.0,
                    format="%.2f",
                )
                outras_d = p3.number_input(
                    "Deduções p/ Modelo Completo (Saúde/Educ./INSS) R$",
                    min_value=0.0,
                    value=float(param_usuario["outras_deducoes_completa"]),
                    step=200.0,
                    format="%.2f",
                )
                n_dep_anual = p4.number_input(
                    "Dependentes na DIRPF",
                    min_value=0,
                    max_value=20,
                    value=int(param_usuario["num_dependentes_anual"]),
                    step=1,
                )
                if st.form_submit_button("Salvar Parâmetros Anuais", use_container_width=True):
                    run_exec(
                        """
                        INSERT INTO parametros_anuais_usuario (
                            ano_calendario, outras_rendas_tributaveis, outro_irrf_retido,
                            outras_deducoes_completa, num_dependentes_anual
                        ) VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (ano_calendario) DO UPDATE SET
                            outras_rendas_tributaveis = EXCLUDED.outras_rendas_tributaveis,
                            outro_irrf_retido = EXCLUDED.outro_irrf_retido,
                            outras_deducoes_completa = EXCLUDED.outras_deducoes_completa,
                            num_dependentes_anual = EXCLUDED.num_dependentes_anual
                        """,
                        (ano_selecionado, outras_r, outro_ir, outras_d, int(n_dep_anual)),
                    )
                    st.success("Parâmetros anuais salvos.")
                    st.rerun()

        simp = projecao_anual["simplificada"]
        comp = projecao_anual["completa"]

        c_simp, c_comp = st.columns(2)
        with c_simp:
            st.markdown("### ✅ Declaração Simplificada (Ajustado ao Simples)")
            st.metric("Rendimento Tributável Total", brl(projecao_anual["rend_total_tributavel"]))
            st.metric(
                f"Desconto Simplificado ({float(regra_anual_atual['desconto_simplificado_pct']):.0f}% lim. {brl(regra_anual_atual['desconto_simplificado_teto'])})",
                brl(simp["desconto"]),
            )
            st.metric("Imposto Devido (após redutor)", brl(simp["imposto_devido"]))
            st.metric("Total já Pago (DARF PF + IRRF PJ + Outros)", brl(projecao_anual["total_ja_pago"]))
            if simp["saldo"] > 0:
                st.error(f"**IRPF a Pagar na DIRPF {ano_selecionado + 1}: {brl(simp['saldo'])}**")
            elif simp["saldo"] < 0:
                st.success(f"**IRPF a Restituir na DIRPF {ano_selecionado + 1}: {brl(abs(simp['saldo']))}**")
            else:
                st.info("**Saldo Zerado (R$ 0,00)**")

        with c_comp:
            st.markdown("### 📋 Comparativo — Declaração Completa")
            st.metric("Rendimento Tributável Total", brl(projecao_anual["rend_total_tributavel"]))
            st.metric("Total Deduções Legais", brl(comp["desconto"]))
            st.metric("Imposto Devido (após redutor)", brl(comp["imposto_devido"]))
            st.metric("Total já Pago (DARF PF + IRRF PJ + Outros)", brl(projecao_anual["total_ja_pago"]))
            if comp["saldo"] > 0:
                st.warning(f"**IRPF a Pagar (Completa): {brl(comp['saldo'])}**")
            elif comp["saldo"] < 0:
                st.success(f"**IRPF a Restituir (Completa): {brl(abs(comp['saldo']))}**")
            else:
                st.info("**Saldo Zerado (R$ 0,00)**")

        st.info(
            f"Regra anual utilizada: **{regra_anual_atual['nome']}** | "
            f"Modelo mais econômico para o cenário atual: **Declaração {projecao_anual['melhor_modelo']}**."
        )

    # ==========================================================================
    # ABA 5: ALÍQUOTAS & LEIS (TOTALMENTE EDITÁVEL)
    # ==========================================================================
    with abas[4]:
        st.subheader("Gestão de Alíquotas, Faixas e Novas Leis (2026, 2027 e Futuros)")
        st.caption(
            "Edite as alíquotas existentes ou crie novas vigências sempre que houver alteração na tabela progressiva, "
            "no teto do desconto simplificado ou nas regras de isenção/redutor."
        )

        sub_m, sub_a = st.tabs(["📅 Regras Mensais (DARF Carnê-Leão)", "📆 Regras Anuais (DIRPF)"])

        with sub_m:
            opcoes_rm = [f"#{r['id']} — {r['nome']} ({r['vigencia_inicio']} a {r['vigencia_fim']})" for r in regras_mensais]
            opcoes_rm.append("➕ Criar Nova Vigência Mensal")
            escolha_rm = st.selectbox("Selecionar Regra Mensal", opcoes_rm)

            if escolha_rm == "➕ Criar Nova Vigência Mensal":
                rm_atual = {
                    "id": None,
                    "nome": "Nova Lei IRPF (Ex: 2028)",
                    "vigencia_inicio": dt.date(2028, 1, 1),
                    "vigencia_fim": dt.date(2028, 12, 31),
                    "desconto_simplificado": 607.20,
                    "deducao_dependente": 189.59,
                    "usa_redutor_novo": True,
                    "redutor_isencao_ate": 5000.00,
                    "redutor_parcial_ate": 7350.00,
                    "redutor_maximo": 312.89,
                    "redutor_coef_a": 978.6200,
                    "redutor_coef_b": 0.133145,
                    "faixas_json": json.dumps(FAIXAS_MENSAIS_2026_PADRAO),
                }
            else:
                id_rm = int(escolha_rm.split("—")[0].replace("#", "").strip())
                rm_atual = next(r for r in regras_mensais if int(r["id"]) == id_rm)

            c1, c2, c3 = st.columns([2.0, 1.0, 1.0])
            nome_rm = c1.text_input("Nome da Regra / Lei", value=rm_atual["nome"], key="rm_nome")
            vig_ini = c2.date_input("Início da Vigência", value=rm_atual["vigencia_inicio"], format="DD/MM/YYYY", key="rm_ini")
            vig_fim = c3.date_input("Fim da Vigência", value=rm_atual["vigencia_fim"], format="DD/MM/YYYY", key="rm_fim")

            p1, p2, p3 = st.columns(3)
            desc_s_m = p1.number_input("Desconto Simplificado Mensal (R$)", value=float(rm_atual["desconto_simplificado"]), format="%.2f", key="rm_desc")
            ded_dep_m = p2.number_input("Dedução por Dependente (R$)", value=float(rm_atual["deducao_dependente"]), format="%.2f", key="rm_dep")
            usa_red_m = p3.checkbox("Aplicar Redutor de Isenção (Nova Lei)", value=bool(rm_atual["usa_redutor_novo"]), key="rm_usa_red")

            r1, r2, r3, r4, r5 = st.columns(5)
            red_isen = r1.number_input("Isenção Total até (R$)", value=float(rm_atual["redutor_isencao_ate"]), format="%.2f", key="rm_ri")
            red_parc = r2.number_input("Redução Gradual até (R$)", value=float(rm_atual["redutor_parcial_ate"]), format="%.2f", key="rm_rp")
            red_max = r3.number_input("Redutor Máximo (R$)", value=float(rm_atual["redutor_maximo"]), format="%.2f", key="rm_rmax")
            red_a = r4.number_input("Coeficiente A (Const.)", value=float(rm_atual["redutor_coef_a"]), format="%.4f", key="rm_ra")
            red_b = r5.number_input("Coeficiente B (Fator)", value=float(rm_atual["redutor_coef_b"]), format="%.6f", key="rm_rb")

            st.markdown("##### Tabela Progressiva Mensal (deixe `limite` vazio/nulo na última faixa)")
            df_faixas_m = pd.DataFrame(json.loads(rm_atual["faixas_json"]))
            df_faixas_m_edit = st.data_editor(
                df_faixas_m,
                num_rows="dynamic",
                use_container_width=True,
                key="editor_faixas_m",
                column_config={
                    "limite": st.column_config.NumberColumn("Limite Superior (R$)", format="%.2f"),
                    "aliquota": st.column_config.NumberColumn("Alíquota (%)", format="%.2f"),
                    "deducao": st.column_config.NumberColumn("Parcela a Deduzir (R$)", format="%.2f"),
                },
            )

            col_bm1, col_bm2 = st.columns([2, 1])
            if col_bm1.button("💾 Salvar Regra Mensal", use_container_width=True):
                faixas_limpas = []
                for _, row in df_faixas_m_edit.iterrows():
                    lim_val = None if pd.isna(row["limite"]) or float(row["limite"]) <= 0 else round(float(row["limite"]), 2)
                    faixas_limpas.append(
                        {
                            "limite": lim_val,
                            "aliquota": round(float(row["aliquota"]), 2),
                            "deducao": round(float(row["deducao"]), 2),
                        }
                    )
                if rm_atual["id"] is None:
                    run_exec(
                        """
                        INSERT INTO regras_mensais (
                            nome, vigencia_inicio, vigencia_fim, desconto_simplificado,
                            deducao_dependente, usa_redutor_novo, redutor_isencao_ate,
                            redutor_parcial_ate, redutor_maximo, redutor_coef_a, redutor_coef_b, faixas_json
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            nome_rm, vig_ini, vig_fim, desc_s_m, ded_dep_m, usa_red_m,
                            red_isen, red_parc, red_max, red_a, red_b, json.dumps(faixas_limpas),
                        ),
                    )
                else:
                    run_exec(
                        """
                        UPDATE regras_mensais SET
                            nome=%s, vigencia_inicio=%s, vigencia_fim=%s, desconto_simplificado=%s,
                            deducao_dependente=%s, usa_redutor_novo=%s, redutor_isencao_ate=%s,
                            redutor_parcial_ate=%s, redutor_maximo=%s, redutor_coef_a=%s,
                            redutor_coef_b=%s, faixas_json=%s
                        WHERE id=%s
                        """,
                        (
                            nome_rm, vig_ini, vig_fim, desc_s_m, ded_dep_m, usa_red_m,
                            red_isen, red_parc, red_max, red_a, red_b, json.dumps(faixas_limpas),
                            int(rm_atual["id"]),
                        ),
                    )
                st.success("Regra mensal salva no Neon PostgreSQL.")
                st.rerun()

            if rm_atual["id"] is not None and len(regras_mensais) > 1:
                if col_bm2.button("🗑️ Excluir esta Regra", use_container_width=True):
                    run_exec("DELETE FROM regras_mensais WHERE id = %s", (int(rm_atual["id"]),))
                    st.warning("Regra mensal removida.")
                    st.rerun()

        with sub_a:
            anos_ra = [int(r["ano_calendario"]) for r in regras_anuais]
            opcoes_ra = [f"{a} (DIRPF {a + 1})" for a in anos_ra] + ["➕ Criar Regra para Novo Ano"]
            escolha_ra = st.selectbox("Selecionar Regra Anual", opcoes_ra)

            if escolha_ra == "➕ Criar Regra para Novo Ano":
                novo_ano_sug = max(anos_ra) + 1 if anos_ra else 2029
                ra_atual = {
                    "ano_calendario": novo_ano_sug,
                    "nome": f"Ano-Calendário {novo_ano_sug} (DIRPF {novo_ano_sug + 1})",
                    "desconto_simplificado_pct": 20.00,
                    "desconto_simplificado_teto": 16754.34,
                    "deducao_dependente_anual": 2275.08,
                    "usa_redutor_novo": True,
                    "redutor_isencao_ate": 60000.00,
                    "redutor_parcial_ate": 88200.00,
                    "redutor_maximo": 2694.15,
                    "redutor_coef_a": 8429.7300,
                    "redutor_coef_b": 0.095575,
                    "faixas_json": json.dumps(FAIXAS_ANUAIS_2026_PADRAO),
                }
            else:
                ano_ra = int(escolha_ra.split(" ")[0])
                ra_atual = next(r for r in regras_anuais if int(r["ano_calendario"]) == ano_ra)

            a1, a2 = st.columns([1.0, 2.5])
            ano_cal_in = a1.number_input("Ano-Calendário", min_value=2024, max_value=2050, value=int(ra_atual["ano_calendario"]), step=1)
            nome_ra = a2.text_input("Descrição da Regra Anual", value=ra_atual["nome"], key="ra_nome")

            b1, b2, b3, b4 = st.columns(4)
            pct_s_a = b1.number_input("Desconto Simplificado (%)", value=float(ra_atual["desconto_simplificado_pct"]), format="%.2f")
            teto_s_a = b2.number_input("Teto Desconto Simplificado (R$)", value=float(ra_atual["desconto_simplificado_teto"]), format="%.2f")
            dep_a = b3.number_input("Dedução Dependente Anual (R$)", value=float(ra_atual["deducao_dependente_anual"]), format="%.2f")
            usa_red_a = b4.checkbox("Aplicar Redutor Anual (Nova Lei)", value=bool(ra_atual["usa_redutor_novo"]), key="ra_usa_red")

            ar1, ar2, ar3, ar4, ar5 = st.columns(5)
            ra_isen = ar1.number_input("Isenção Anual até (R$)", value=float(ra_atual["redutor_isencao_ate"]), format="%.2f", key="ra_ri")
            ra_parc = ar2.number_input("Redução Gradual até (R$)", value=float(ra_atual["redutor_parcial_ate"]), format="%.2f", key="ra_rp")
            ra_max = ar3.number_input("Redutor Máx. Anual (R$)", value=float(ra_atual["redutor_maximo"]), format="%.2f", key="ra_rmax")
            ra_ca = ar4.number_input("Coef. A Anual", value=float(ra_atual["redutor_coef_a"]), format="%.4f", key="ra_ca")
            ra_cb = ar5.number_input("Coef. B Anual", value=float(ra_atual["redutor_coef_b"]), format="%.6f", key="ra_cb")

            st.markdown("##### Tabela Progressiva Anual (deixe `limite` vazio/nulo na última faixa)")
            df_faixas_a = pd.DataFrame(json.loads(ra_atual["faixas_json"]))
            df_faixas_a_edit = st.data_editor(
                df_faixas_a,
                num_rows="dynamic",
                use_container_width=True,
                key="editor_faixas_a",
                column_config={
                    "limite": st.column_config.NumberColumn("Limite Anual (R$)", format="%.2f"),
                    "aliquota": st.column_config.NumberColumn("Alíquota (%)", format="%.2f"),
                    "deducao": st.column_config.NumberColumn("Parcela a Deduzir (R$)", format="%.2f"),
                },
            )

            if st.button("💾 Salvar Regra Anual", use_container_width=True):
                faixas_a_limpas = []
                for _, row in df_faixas_a_edit.iterrows():
                    lim_val = None if pd.isna(row["limite"]) or float(row["limite"]) <= 0 else round(float(row["limite"]), 2)
                    faixas_a_limpas.append(
                        {
                            "limite": lim_val,
                            "aliquota": round(float(row["aliquota"]), 2),
                            "deducao": round(float(row["deducao"]), 2),
                        }
                    )
                run_exec(
                    """
                    INSERT INTO regras_anuais (
                        ano_calendario, nome, desconto_simplificado_pct, desconto_simplificado_teto,
                        deducao_dependente_anual, usa_redutor_novo, redutor_isencao_ate,
                        redutor_parcial_ate, redutor_maximo, redutor_coef_a, redutor_coef_b, faixas_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (ano_calendario) DO UPDATE SET
                        nome = EXCLUDED.nome,
                        desconto_simplificado_pct = EXCLUDED.desconto_simplificado_pct,
                        desconto_simplificado_teto = EXCLUDED.desconto_simplificado_teto,
                        deducao_dependente_anual = EXCLUDED.deducao_dependente_anual,
                        usa_redutor_novo = EXCLUDED.usa_redutor_novo,
                        redutor_isencao_ate = EXCLUDED.redutor_isencao_ate,
                        redutor_parcial_ate = EXCLUDED.redutor_parcial_ate,
                        redutor_maximo = EXCLUDED.redutor_maximo,
                        redutor_coef_a = EXCLUDED.redutor_coef_a,
                        redutor_coef_b = EXCLUDED.redutor_coef_b,
                        faixas_json = EXCLUDED.faixas_json
                    """,
                    (
                        int(ano_cal_in), nome_ra, pct_s_a, teto_s_a, dep_a, usa_red_a,
                        ra_isen, ra_parc, ra_max, ra_ca, ra_cb, json.dumps(faixas_a_limpas),
                    ),
                )
                st.success(f"Regra anual de {int(ano_cal_in)} salva com sucesso.")
                st.rerun()

    # ==========================================================================
    # ABA 6: RELATÓRIO PDF (FORMATO A4)
    # ==========================================================================
    with abas[5]:
        st.subheader(f"Exportação de Relatório Tributário em PDF (A4) — {ano_selecionado}")
        st.write(
            "O documento A4 inclui o resumo consolidado do ano, a tabela mensal de DARFs (PF) e retenções (PJ), "
            f"a projeção completa da **DIRPF {ano_selecionado + 1}** (Simplificada vs. Completa) e o extrato detalhado "
            "das taxas retidas pela administradora imobiliária."
        )

        pdf_bytes = gerar_pdf_a4(ano_selecionado, df_mensal, projecao_anual, lancamentos)
        st.download_button(
            label=f"⬇️ Baixar Relatório Completo PDF A4 ({ano_selecionado})",
            data=pdf_bytes,
            file_name=f"Relatorio_DARF_IRPF_Alugueis_{ano_selecionado}.pdf",
            mime="application/pdf",
            use_container_width=True,
        )


if __name__ == "__main__":
    main()
