"""
Testes do RAG (Etapa 3) que NÃO precisam de internet nem de banco:
- extração de termos e busca por palavras-chave (RAG simples);
- similaridade do cosseno e ordenação (RAG embeddings);
- sincronização incremental dos embeddings (banco e Gemini simulados).

Rodar:  python testar_rag.py
"""

import rag

DOCS = [
    {"chave": "movimento:1", "titulo": "Movimento #1",
     "texto": "Movimento #1 - CONTA A PAGAR. Fornecedor: IGUAÇU MÁQUINAS LTDA. "
              "Classificação: MANUTENÇÃO E OPERAÇÃO. Descrição: Óleo Diesel S10."},
    {"chave": "movimento:2", "titulo": "Movimento #2",
     "texto": "Movimento #2 - CONTA A PAGAR. Fornecedor: AGRO SEMENTES SA. "
              "Classificação: INSUMOS AGRÍCOLAS. Descrição: Sementes de soja."},
    {"chave": "pessoa:3", "titulo": "Fornecedor #3",
     "texto": "Cadastro de Fornecedor #3: HIDRO TUBOS LTDA. CNPJ 11.111.111/0001-00."},
]


def teste_termos():
    t = rag.extrair_termos("Quais as despesas com combustível do Iguaçu?")
    assert "IGUACU" in t and "COMBUSTIVEL" in t, t
    assert "QUAIS" not in t and "AS" not in t and "COM" not in t, t
    print("ok termos:", t)


def teste_simples():
    r = rag.recuperar_simples(DOCS, "quanto comprei de sementes?")
    assert r and r[0]["chave"] == "movimento:2", r
    r = rag.recuperar_simples(DOCS, "fornecedores iguaçu")   # plural casa com singular
    assert r[0]["chave"] == "movimento:1", r
    assert rag.recuperar_simples(DOCS, "xyzabc") == []
    print("ok simples")


def teste_cosseno():
    assert abs(rag.similaridade_cosseno([1, 0], [1, 0]) - 1) < 1e-9
    assert abs(rag.similaridade_cosseno([1, 0], [0, 1])) < 1e-9
    assert rag.similaridade_cosseno([0, 0], [1, 1]) == 0.0
    print("ok cosseno")


class FakeCur:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows


class FakeConn:
    """Simula só os SQLs que sincronizar_embeddings/recuperar_semantico usam."""
    def __init__(self): self.t = {}
    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        if s.startswith("SELECT chave, hash"):
            return FakeCur([{"chave": k, "hash": v["hash"]} for k, v in self.t.items()])
        if s.startswith("INSERT INTO rag_embeddings"):
            c, ti, co, h, e = params
            self.t[c] = {"chave": c, "titulo": ti, "conteudo": co, "hash": h, "embedding": e}
            return FakeCur([])
        if s.startswith("DELETE FROM rag_embeddings"):
            self.t.pop(params[0], None); return FakeCur([])
        if s.startswith("SELECT chave, titulo, conteudo, embedding"):
            return FakeCur([v for k, v in self.t.items() if k != params[0]])
        raise AssertionError(sql)


def teste_sync_e_semantico():
    chamadas = []

    def falso(textos, tarefa):
        chamadas.append((len(textos), tarefa))
        # vetor 2D: "diesel/combustível" -> eixo X ; "semente" -> eixo Y
        out = []
        for t in textos:
            u = t.upper()
            x = 1.0 if ("DIESEL" in u or "COMBUST" in u) else 0.0
            y = 1.0 if "SEMENTE" in u else 0.0
            out.append([x, y] if (x or y) else [0.1, 0.1])
        return out

    rag.gerar_embeddings = falso
    conn = FakeConn()

    r = rag.sincronizar_embeddings(conn, DOCS)
    assert r["novosOuAlterados"] == 3 and r["removidos"] == 0, r

    r = rag.sincronizar_embeddings(conn, DOCS)           # nada mudou -> não chama a API
    assert r["novosOuAlterados"] == 0 and len(chamadas) == 1, (r, chamadas)

    alterado = [dict(DOCS[0], texto=DOCS[0]["texto"] + " Valor R$ 10,00"), DOCS[1]]
    r = rag.sincronizar_embeddings(conn, alterado)       # 1 alterado, 1 removido
    assert r["novosOuAlterados"] == 1 and r["removidos"] == 1, r

    top = rag.recuperar_semantico(conn, [1.0, 0.0], k=2)  # pergunta "combustível"
    assert top[0]["chave"] == "movimento:1", top
    print("ok sync incremental + busca semântica")


if __name__ == "__main__":
    teste_termos(); teste_simples(); teste_cosseno(); teste_sync_e_semantico()
    print("\nTODOS OS TESTES DO RAG PASSARAM")
