import { useState } from 'react';
import { AlertCircle, Bot, Columns2, Loader2, Search, Sparkles } from 'lucide-react';
import { api } from '../api';
import type { RagResposta } from '../types';

type Modo = 'simples' | 'semantica';

const EXEMPLOS = [
  'Quanto gastei no total com despesas?',
  'Quais notas são do fornecedor Iguaçu?',
  'Quanto gastei com combustível?',
  'Quais parcelas vencem neste mês?',
  'Qual faturado tem mais despesas?',
];

const TITULO: Record<Modo, string> = {
  simples: 'RAG Simples (palavras-chave)',
  semantica: 'RAG Semântico (embeddings)',
};

function Resultado({ modo, r, erro, carregando }: {
  modo: Modo;
  r: RagResposta | null;
  erro: string | null;
  carregando: boolean;
}) {
  return (
    <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-5 space-y-3 min-w-0">
      <h3 className="font-bold text-slate-800 flex items-center gap-2">
        {modo === 'simples' ? (
          <Search className="w-4 h-4 text-emerald-600" />
        ) : (
          <Sparkles className="w-4 h-4 text-violet-600" />
        )}
        {TITULO[modo]}
      </h3>

      {carregando && (
        <p className="text-sm text-slate-500 flex items-center gap-2">
          <Loader2 className="w-4 h-4 animate-spin" /> Consultando o banco e a IA...
        </p>
      )}

      {erro && (
        <p className="p-3 text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg flex gap-2">
          <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" /> {erro}
        </p>
      )}

      {r && (
        <>
          <div className="p-4 rounded-lg bg-emerald-50 border border-emerald-200 text-slate-800 whitespace-pre-wrap text-sm leading-relaxed">
            {r.resposta}
          </div>

          <p className="text-xs text-slate-500">
            LLM: {r.modeloLlm}
            {r.modeloEmbedding && <> · Embeddings: {r.modeloEmbedding}</>} · {r.totalDocumentos} documentos
            no banco
            {r.termos && r.termos.length > 0 && <> · termos: {r.termos.join(', ')}</>}
            {r.indexacao && r.indexacao.novosOuAlterados > 0 && (
              <> · {r.indexacao.novosOuAlterados} documento(s) indexado(s) agora</>
            )}
          </p>

          <details className="text-sm" open>
            <summary className="cursor-pointer font-semibold text-slate-700">
              Trechos recuperados do banco ({r.contexto.length})
            </summary>
            <ul className="mt-2 space-y-2">
              {r.contexto.map((c) => (
                <li key={c.chave} className="p-2.5 rounded-lg bg-slate-50 border border-slate-200">
                  <p className="text-xs font-bold text-slate-600 flex justify-between gap-2">
                    <span>{c.titulo}</span>
                    <span>
                      {c.score === null
                        ? 'sempre incluído'
                        : modo === 'semantica'
                          ? `similaridade ${c.score.toFixed(3)}`
                          : `pontos ${c.score}`}
                    </span>
                  </p>
                  <p className="text-xs text-slate-600 whitespace-pre-wrap mt-1">{c.texto}</p>
                </li>
              ))}
            </ul>
          </details>
        </>
      )}
    </div>
  );
}

/** Tela de consulta com RAG: pergunta em linguagem natural sobre o banco. */
export function ConsultaRag() {
  const [pergunta, setPergunta] = useState('');
  const [modos, setModos] = useState<Modo[]>([]);
  const [resp, setResp] = useState<Partial<Record<Modo, RagResposta | null>>>({});
  const [erros, setErros] = useState<Partial<Record<Modo, string | null>>>({});
  const [carregando, setCarregando] = useState<Partial<Record<Modo, boolean>>>({});

  async function consultar(lista: Modo[]) {
    if (pergunta.trim().length < 3) return;

    setModos(lista);
    setResp({});
    setErros({});
    setCarregando(Object.fromEntries(lista.map((m) => [m, true])));

    await Promise.all(
      lista.map(async (m) => {
        try {
          const r = await api<RagResposta>(`/api/rag/${m}`, { json: { pergunta } });
          setResp((a) => ({ ...a, [m]: r }));
        } catch (e) {
          setErros((a) => ({ ...a, [m]: e instanceof Error ? e.message : 'Erro inesperado.' }));
        } finally {
          setCarregando((a) => ({ ...a, [m]: false }));
        }
      }),
    );
  }

  const ocupado = Object.values(carregando).some(Boolean);

  return (
    <div className="space-y-5">
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
        <div>
          <h2 className="text-lg font-bold text-slate-800 flex items-center gap-2">
            <Bot className="w-5 h-5 text-emerald-600" /> Consulta Inteligente (RAG)
          </h2>
          <p className="text-sm text-slate-600">
            Pergunte em português sobre notas, contas, fornecedores e despesas. A IA responde usando os dados
            do banco.
          </p>
        </div>

        <textarea
          value={pergunta}
          onChange={(e) => setPergunta(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !ocupado) consultar(['simples', 'semantica']);
          }}
          rows={3}
          maxLength={500}
          placeholder="Ex.: Quanto gastei com combustível este ano?"
          className="w-full border border-slate-300 rounded-lg p-3 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
        />

        <div className="flex flex-wrap gap-2">
          {EXEMPLOS.map((e) => (
            <button
              key={e}
              onClick={() => setPergunta(e)}
              className="text-xs px-2.5 py-1 rounded-full border border-slate-300 text-slate-600 hover:bg-slate-100"
            >
              {e}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            disabled={ocupado || pergunta.trim().length < 3}
            onClick={() => consultar(['simples'])}
            className="px-4 py-2 text-sm font-medium rounded-lg bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50 flex items-center gap-1.5"
          >
            <Search className="w-4 h-4" /> RAG Simples
          </button>

          <button
            disabled={ocupado || pergunta.trim().length < 3}
            onClick={() => consultar(['semantica'])}
            className="px-4 py-2 text-sm font-medium rounded-lg bg-violet-600 text-white hover:bg-violet-700 disabled:opacity-50 flex items-center gap-1.5"
          >
            <Sparkles className="w-4 h-4" /> RAG Semântico
          </button>

          <button
            disabled={ocupado || pergunta.trim().length < 3}
            onClick={() => consultar(['simples', 'semantica'])}
            className="px-4 py-2 text-sm font-medium rounded-lg border border-slate-300 text-slate-700 hover:bg-slate-100 disabled:opacity-50 flex items-center gap-1.5"
          >
            <Columns2 className="w-4 h-4" /> Comparar os dois
          </button>
        </div>
      </section>

      {modos.length > 0 && (
        <div className={`grid gap-5 ${modos.length > 1 ? 'lg:grid-cols-2' : ''}`}>
          {modos.map((m) => (
            <Resultado
              key={m}
              modo={m}
              r={resp[m] ?? null}
              erro={erros[m] ?? null}
              carregando={!!carregando[m]}
            />
          ))}
        </div>
      )}
    </div>
  );
}
