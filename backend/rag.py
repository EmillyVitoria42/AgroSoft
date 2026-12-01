"""
RAG (Retrieval-Augmented Generation) do AgroSoft - Etapa 3.

Perguntas em linguagem natural sobre os dados do banco, respondidas por
uma LLM (Groq) usando SOMENTE os trechos recuperados do banco.

Dois modos de recuperação:

1. RAG SIMPLES      -> busca por palavras-chave (lexical). Tira as palavras
                       vazias da pergunta, procura os termos nos documentos
                       e ordena pela quantidade de termos encontrados.
2. RAG EMBEDDINGS   -> busca semântica. Cada documento e a pergunta viram
                       vetores (embeddings, Gemini); os documentos mais
                       parecidos (similaridade do cosseno) são recuperados,
                       mesmo sem palavras em comum (ex.: "diesel" ~ "combustível").

Fluxo (os dois modos):

    pergunta -> recuperação (top K) -> prompt com o contexto -> LLM -> resposta

"Documentos" = textos curtos montados a partir do banco:
    - um por movimento (conta a pagar/receber) com parcelas e classificações
    - um por cadastro (fornecedor/cliente, faturado, tipo de despesa/receita)
    - um RESUMO GERAL com totais (sempre enviado ao LLM, para perguntas de
      soma/quantidade que um top-K de documentos não conseguiria responder)

Variáveis de ambiente:
    GROQ_API_KEY / GROQ_MODEL     LLM que redige a resposta (já usada no projeto)
    GEMINI_API_KEY                chave do Google AI Studio (embeddings)
    GEMINI_EMBED_MODEL            opcional, padrão: gemini-embedding-001
"""

import hashlib
import math
import os
import re
import time
import unicodedata
from typing import Dict, List, Optional

TOP_K = 8
DIM_EMBEDDING = 768
LOTE_EMBEDDING = 50
CHAVE_RESUMO = "resumo:geral"


class ErroRag(Exception):

    def __init__(self, mensagem: str, status: int = 502):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


# ============================================================
# TEXTO
# ============================================================


def normalizar(valor) -> str:
    """MAIÚSCULAS, sem acentos, sem espaços repetidos."""

    texto = unicodedata.normalize("NFKD", str(valor or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))

    return re.sub(r"\s+", " ", texto).strip().upper()


def _brl(valor) -> str:
    texto = f"{float(valor or 0):,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _data_br(iso) -> str:
    if not iso:
        return "-"
    a, m, d = str(iso)[:10].split("-")
    return f"{d}/{m}/{a}"


PALAVRAS_VAZIAS = set(
    normalizar(
        """
        a o as os um uma uns umas de do da dos das em no na nos nas por para
        com sem sobre entre ate que qual quais quem quando onde como quanto
        quantos quantas quanta e ou mas se ao aos eu me meu minha meus minhas
        voce ja foi foram ser sao esta estao tem ter teve tenho existe existem
        ha mostre mostra liste lista listar diga fale informe quero gostaria
        saber favor pode pelo pela pelos pelas isso isto esse essa esses essas
        todo todos toda todas ultimo ultima ultimos ultimas dia mes ano
        """
    ).split()
)


def extrair_termos(pergunta: str) -> List[str]:
    """Palavras relevantes da pergunta (sem acento, sem palavras vazias)."""

    brutos = re.findall(r"[A-Z0-9]+", normalizar(pergunta))

    termos: List[str] = []

    for t in brutos:

        if t in PALAVRAS_VAZIAS or len(t) < 2:
            continue

        if t not in termos:
            termos.append(t)

    return termos


def _radical(termo: str) -> str:
    """Radical simples: 'fornecedores' casa com 'fornecedor'."""

    if termo.isdigit() or len(termo) < 6:
        return termo

    return termo[: max(5, len(termo) - 3)]


# ============================================================
# DOCUMENTOS (montados a partir do banco)
# ============================================================


def montar_documentos(conn) -> List[Dict]:
    """
    Lê o banco e devolve uma lista de documentos:
    {"chave", "titulo", "texto"}. Só registros ATIVOS.
    """

    import servicos  # import tardio: evita dependência no teste puro

    docs: List[Dict] = []

    # ---- parcelas agrupadas por movimento (uma consulta só) ----
    parcelas: Dict[int, List[str]] = {}

    for p in conn.execute(
        "SELECT movimento_id, identificacao, data_vencimento, valor "
        "FROM parcela_contas WHERE status = 'ATIVO' "
        "ORDER BY movimento_id, numero"
    ).fetchall():
        parcelas.setdefault(p["movimento_id"], []).append(
            f"{p['identificacao']} vence {_data_br(p['data_vencimento'])} "
            f"valor {_brl(p['valor'])}"
        )

    # ---- movimentos ----
    rotulos = {
        "APAGAR": ("CONTA A PAGAR (despesa)", "Fornecedor"),
        "ARECEBER": ("CONTA A RECEBER (receita)", "Cliente"),
    }

    for tipo, (nome_tipo, rotulo_pessoa) in rotulos.items():

        for m in servicos.listar_movimentos(conn, tipo, None, "ATIVO"):

            texto = (
                f"Movimento #{m['id']} - {nome_tipo}. "
                f"Documento/Nota Fiscal: {m['numeroDocumento'] or '-'}. "
                f"Emissão: {_data_br(m['dataEmissao'])}. "
                f"{rotulo_pessoa}: {m['pessoa']}. "
                f"Faturado: {m['faturado']}. "
                f"Classificação: {m['classificacoes'] or '-'}. "
                f"Valor total: {_brl(m['valorTotal'])}. "
                f"Descrição dos itens: {m['descricao'] or '-'}. "
                f"Parcelas ({m['parcelas']}): "
                f"{'; '.join(parcelas.get(m['id'], [])) or '-'}."
            )

            docs.append(
                {
                    "chave": f"movimento:{m['id']}",
                    "titulo": f"Movimento #{m['id']} ({nome_tipo})",
                    "texto": texto,
                }
            )

    # ---- cadastros ----
    for tipo, nome in (
        ("CLIENTE-FORNECEDOR", "Fornecedor/Cliente"),
        ("FATURADO", "Faturado"),
    ):
        for p in servicos.listar_pessoas(conn, tipo, None, "ATIVO"):

            docs.append(
                {
                    "chave": f"pessoa:{p['id']}",
                    "titulo": f"{nome} #{p['id']}",
                    "texto": (
                        f"Cadastro de {nome} #{p['id']}: "
                        f"{p['razaoSocial']}. "
                        f"Nome fantasia: {p['fantasia'] or '-'}. "
                        f"Documento (CNPJ/CPF): {p['documento'] or '-'}."
                    ),
                }
            )

    for tipo, nome in (
        ("DESPESA", "Tipo de despesa"),
        ("RECEITA", "Tipo de receita"),
    ):
        for c in servicos.listar_classificacoes(conn, tipo, None, "ATIVO"):

            docs.append(
                {
                    "chave": f"classificacao:{c['id']}",
                    "titulo": f"{nome} #{c['id']}",
                    "texto": (
                        f"Cadastro de {nome} #{c['id']}: {c['descricao']}."
                    ),
                }
            )

    return docs


def montar_resumo(conn) -> Dict:
    """
    Documento com totais do banco inteiro. Vai SEMPRE para o LLM:
    perguntas como "quanto gastei no total?" precisam de todos os
    registros, não só dos K mais parecidos.
    """

    linhas: List[str] = ["RESUMO GERAL DO BANCO (somente registros ATIVOS):"]

    for r in conn.execute(
        "SELECT tipo, count(*) AS qtd, coalesce(sum(valor_total),0) AS total "
        "FROM movimento_contas WHERE status = 'ATIVO' GROUP BY tipo"
    ).fetchall():
        nome = "Contas a pagar" if r["tipo"] == "APAGAR" else "Contas a receber"
        linhas.append(
            f"- {nome}: {r['qtd']} movimento(s), total {_brl(r['total'])}."
        )

    sql_grupos = [
        (
            "Total por classificação (tipo de despesa/receita)",
            "SELECT c.descricao AS nome, count(*) AS qtd, "
            "sum(m.valor_total) AS total "
            "FROM movimento_contas m "
            "JOIN movimento_classificacao mc ON mc.movimento_id = m.id "
            "JOIN classificacao c ON c.id = mc.classificacao_id "
            "WHERE m.status = 'ATIVO' GROUP BY c.descricao "
            "ORDER BY total DESC",
        ),
        (
            "Total por fornecedor/cliente",
            "SELECT p.razao_social AS nome, count(*) AS qtd, "
            "sum(m.valor_total) AS total "
            "FROM movimento_contas m JOIN pessoas p ON p.id = m.pessoa_id "
            "WHERE m.status = 'ATIVO' GROUP BY p.razao_social "
            "ORDER BY total DESC",
        ),
        (
            "Total por faturado",
            "SELECT f.razao_social AS nome, count(*) AS qtd, "
            "sum(m.valor_total) AS total "
            "FROM movimento_contas m JOIN pessoas f ON f.id = m.faturado_id "
            "WHERE m.status = 'ATIVO' GROUP BY f.razao_social "
            "ORDER BY total DESC",
        ),
        (
            "Parcelas por mês de vencimento",
            "SELECT to_char(pc.data_vencimento, 'MM/YYYY') AS nome, "
            "count(*) AS qtd, sum(pc.valor) AS total "
            "FROM parcela_contas pc "
            "JOIN movimento_contas m ON m.id = pc.movimento_id "
            "WHERE pc.status = 'ATIVO' AND m.status = 'ATIVO' "
            "GROUP BY to_char(pc.data_vencimento, 'MM/YYYY'), "
            "date_trunc('month', pc.data_vencimento) "
            "ORDER BY date_trunc('month', pc.data_vencimento)",
        ),
    ]

    for titulo, sql in sql_grupos:

        linhas.append(f"{titulo}:")

        itens = conn.execute(sql).fetchall()

        if not itens:
            linhas.append("- (sem registros)")

        for r in itens:
            linhas.append(
                f"- {r['nome']}: {r['qtd']} registro(s), {_brl(r['total'])}."
            )

    return {
        "chave": CHAVE_RESUMO,
        "titulo": "Resumo geral (totais)",
        "texto": "\n".join(linhas),
    }


# ============================================================
# LLM (Groq) - gera a resposta final
# ============================================================

PROMPT_SISTEMA = """\
Você é o assistente do AgroSoft, sistema financeiro de uma pequena
propriedade rural (contas a pagar e a receber, fornecedores, faturados e
classificações de despesa/receita).

Responda à pergunta do usuário usando SOMENTE os DOCUMENTOS fornecidos,
que foram recuperados do banco de dados.

Regras:
- Responda em português do Brasil, de forma clara e objetiva.
- NÃO invente dados. Se a resposta não estiver nos documentos, diga
  claramente que não encontrou essa informação no banco de dados.
- Cite os identificadores usados (ex.: "Movimento #12", "Nota 345").
- Valores em reais no formato R$ 1.234,56 e datas em dd/mm/aaaa.
- O documento "RESUMO GERAL DO BANCO" traz os totais do banco inteiro:
  use-o para perguntas de soma, total, quantidade ou comparação.
- Os demais documentos são apenas os mais relevantes para a pergunta
  (não são necessariamente todos os registros); se for preciso somar
  registros que podem estar incompletos, avise.
"""


def _cliente_groq():

    from openai import OpenAI

    chave = (os.getenv("GROQ_API_KEY") or "").strip()

    if not chave:
        raise ErroRag("GROQ_API_KEY não configurada no .env.", 500)

    return OpenAI(api_key=chave, base_url="https://api.groq.com/openai/v1")


def _modelo_llm() -> str:
    return (os.getenv("GROQ_MODEL") or "openai/gpt-oss-20b").strip()


def gerar_resposta(pergunta: str, contexto: List[Dict]) -> str:

    blocos = [
        f"[DOCUMENTO {i}] {d['titulo']}\n{d['texto']}"
        for i, d in enumerate(contexto, start=1)
    ]

    mensagem = (
        "DOCUMENTOS RECUPERADOS:\n\n"
        + "\n\n".join(blocos)
        + f"\n\nPERGUNTA: {pergunta}"
    )

    try:
        resp = _cliente_groq().chat.completions.create(
            model=_modelo_llm(),
            temperature=0.2,
            messages=[
                {"role": "system", "content": PROMPT_SISTEMA},
                {"role": "user", "content": mensagem},
            ],
        )

    except ErroRag:
        raise

    except Exception as e:
        msg = str(e)

        if "429" in msg or "rate_limit" in msg.lower():
            raise ErroRag(
                "Limite de requisições da Groq atingido. Aguarde e tente "
                "novamente."
            )

        raise ErroRag(f"Erro ao consultar a LLM (Groq): {msg}")

    return (resp.choices[0].message.content or "").strip()


# ============================================================
# RAG SIMPLES (palavras-chave)
# ============================================================


def pontuar_documento(texto_norm: str, termos: List[str]) -> float:
    """
    Pontuação lexical: cada termo da pergunta encontrado vale 1 ponto
    (casando pelo radical), mais um bônus pequeno pela repetição.
    """

    pontos = 0.0

    for t in termos:

        ocorrencias = texto_norm.count(_radical(t))

        if ocorrencias:
            pontos += 1 + min(ocorrencias - 1, 3) * 0.1

    return pontos


def recuperar_simples(
    docs: List[Dict], pergunta: str, k: int = TOP_K
) -> List[Dict]:

    termos = extrair_termos(pergunta)

    pontuados = []

    for d in docs:

        pontos = pontuar_documento(normalizar(d["texto"]), termos)

        if pontos > 0:
            pontuados.append({**d, "score": round(pontos, 3)})

    pontuados.sort(key=lambda d: d["score"], reverse=True)

    return pontuados[:k]


def consultar_simples(conn, pergunta: str) -> Dict:

    pergunta = _validar_pergunta(pergunta)

    docs = montar_documentos(conn)
    resumo = montar_resumo(conn)

    encontrados = recuperar_simples(docs, pergunta)

    contexto = [{**resumo, "score": None}] + encontrados

    return {
        "modo": "SIMPLES",
        "pergunta": pergunta,
        "resposta": gerar_resposta(pergunta, contexto),
        "termos": extrair_termos(pergunta),
        "totalDocumentos": len(docs),
        "modeloLlm": _modelo_llm(),
        "contexto": contexto,
    }


# ============================================================
# RAG EMBEDDINGS (busca semântica)
# ============================================================


def similaridade_cosseno(a: List[float], b: List[float]) -> float:

    produto = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))

    if na == 0 or nb == 0:
        return 0.0

    return produto / (na * nb)


def _normalizar_vetor(v: List[float]) -> List[float]:

    n = math.sqrt(sum(x * x for x in v))

    return [x / n for x in v] if n else list(v)


def _modelo_embedding() -> str:
    return (os.getenv("GEMINI_EMBED_MODEL") or "gemini-embedding-001").strip()


def _cliente_gemini():

    from google import genai

    chave = (
        os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    ).strip()

    if not chave:
        raise ErroRag(
            "GEMINI_API_KEY não configurada. Crie uma chave gratuita em "
            "aistudio.google.com e coloque no .env (e no Render).",
            500,
        )

    return genai.Client(api_key=chave)


def gerar_embeddings(textos: List[str], tarefa: str) -> List[List[float]]:
    """
    tarefa: RETRIEVAL_DOCUMENT (indexar) ou RETRIEVAL_QUERY (pergunta).
    Devolve vetores normalizados (norma 1) com DIM_EMBEDDING dimensões.
    """

    from google.genai import types

    cliente = _cliente_gemini()

    vetores: List[List[float]] = []

    for i in range(0, len(textos), LOTE_EMBEDDING):

        lote = textos[i : i + LOTE_EMBEDDING]

        for tentativa in range(4):

            try:
                resp = cliente.models.embed_content(
                    model=_modelo_embedding(),
                    contents=lote,
                    config=types.EmbedContentConfig(
                        task_type=tarefa,
                        output_dimensionality=DIM_EMBEDDING,
                    ),
                )
                break

            except Exception as e:
                msg = str(e)

                if tentativa < 3 and (
                    "429" in msg or "RESOURCE_EXHAUSTED" in msg
                ):
                    time.sleep(5 * (tentativa + 1))
                    continue

                raise ErroRag(f"Erro ao gerar embeddings (Gemini): {msg}")

        vetores.extend(_normalizar_vetor(list(e.values)) for e in resp.embeddings)

    return vetores


def _hash(texto: str) -> str:
    return hashlib.sha256(
        (_modelo_embedding() + "|" + texto).encode()
    ).hexdigest()


def sincronizar_embeddings(conn, docs: Optional[List[Dict]] = None) -> Dict:
    """
    Mantém a tabela rag_embeddings em dia com o banco:
    - gera embedding só de documentos novos ou alterados (hash do texto);
    - remove embeddings de registros que não existem mais / foram inativados.
    """

    docs = docs if docs is not None else montar_documentos(conn)

    existentes = {
        r["chave"]: r["hash"]
        for r in conn.execute(
            "SELECT chave, hash FROM rag_embeddings"
        ).fetchall()
    }

    pendentes = [d for d in docs if existentes.get(d["chave"]) != _hash(d["texto"])]

    if pendentes:

        vetores = gerar_embeddings(
            [d["texto"] for d in pendentes], "RETRIEVAL_DOCUMENT"
        )

        for d, v in zip(pendentes, vetores):

            conn.execute(
                "INSERT INTO rag_embeddings "
                "(chave, titulo, conteudo, hash, embedding, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, now()) "
                "ON CONFLICT (chave) DO UPDATE SET "
                "titulo = EXCLUDED.titulo, conteudo = EXCLUDED.conteudo, "
                "hash = EXCLUDED.hash, embedding = EXCLUDED.embedding, "
                "atualizado_em = now()",
                (d["chave"], d["titulo"], d["texto"], _hash(d["texto"]), v),
            )

    chaves_atuais = {d["chave"] for d in docs}

    obsoletas = [c for c in existentes if c not in chaves_atuais]

    for c in obsoletas:
        conn.execute("DELETE FROM rag_embeddings WHERE chave = ?", (c,))

    return {
        "totalDocumentos": len(docs),
        "novosOuAlterados": len(pendentes),
        "removidos": len(obsoletas),
        "modeloEmbedding": _modelo_embedding(),
        "dimensoes": DIM_EMBEDDING,
    }


def recuperar_semantico(
    conn, vetor_pergunta: List[float], k: int = TOP_K
) -> List[Dict]:

    candidatos = []

    for r in conn.execute(
        "SELECT chave, titulo, conteudo, embedding FROM rag_embeddings "
        "WHERE chave <> ?",
        (CHAVE_RESUMO,),
    ).fetchall():

        candidatos.append(
            {
                "chave": r["chave"],
                "titulo": r["titulo"],
                "texto": r["conteudo"],
                "score": round(
                    similaridade_cosseno(vetor_pergunta, list(r["embedding"])),
                    4,
                ),
            }
        )

    candidatos.sort(key=lambda d: d["score"], reverse=True)

    return candidatos[:k]


def consultar_semantica(conn, pergunta: str) -> Dict:

    pergunta = _validar_pergunta(pergunta)

    docs = montar_documentos(conn)
    resumo = montar_resumo(conn)

    sync = sincronizar_embeddings(conn, docs)

    vetor = gerar_embeddings([pergunta], "RETRIEVAL_QUERY")[0]

    encontrados = recuperar_semantico(conn, vetor)

    contexto = [{**resumo, "score": None}] + encontrados

    return {
        "modo": "SEMANTICO",
        "pergunta": pergunta,
        "resposta": gerar_resposta(pergunta, contexto),
        "totalDocumentos": len(docs),
        "modeloLlm": _modelo_llm(),
        "modeloEmbedding": _modelo_embedding(),
        "indexacao": sync,
        "contexto": contexto,
    }


# ============================================================


def _validar_pergunta(pergunta: str) -> str:

    pergunta = (pergunta or "").strip()

    if len(pergunta) < 3:
        raise ErroRag("Digite uma pergunta.", 422)

    if len(pergunta) > 500:
        raise ErroRag("A pergunta deve ter no máximo 500 caracteres.", 422)

    return pergunta
