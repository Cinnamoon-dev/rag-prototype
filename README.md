# RAG local com LLM open source

Assistente de perguntas e respostas sobre documentos próprios (RAG, *Retrieval-Augmented Generation*), que roda inteiro na máquina local: LLM, embeddings, banco vetorial e banco relacional. Nenhum dado sai do computador.

O projeto começa como um protótipo síncrono e enxuto. O objetivo é evoluí-lo em etapas até uma arquitetura de produção, com ingestão assíncrona por filas e workers, deixando registradas as decisões e os trade-offs de cada etapa.

> **Status:** protótipo funcional (v0). A ingestão ainda é síncrona. A próxima etapa é movê-la para filas e workers (ver [Roadmap](#roadmap)).

## Stack

| Camada | Tecnologia | Por quê |
|---|---|---|
| API | FastAPI | Tipagem com Pydantic, documentação OpenAPI automática |
| LLM | Ollama + `qwen2.5:7b` | Roda local em GPU de 6 GB, bom desempenho em português |
| Embeddings | Ollama + `nomic-embed-text` | Leve (~270 MB) e servido pelo mesmo runtime da LLM |
| Banco vetorial | ChromaDB | Busca por similaridade com setup mínimo |
| Banco relacional | PostgreSQL 16 | Metadados dos documentos e histórico de perguntas |
| Infra local | Docker Compose | Postgres e Chroma sobem com um comando |

## Arquitetura atual (v0)

```mermaid
flowchart LR
    U[Cliente] -->|POST /ingest| API[FastAPI]
    U -->|POST /ask| API
    API -->|embeddings e chat| OL[Ollama<br/>qwen2.5:7b<br/>nomic-embed-text]
    API -->|vetores e trechos| CH[(ChromaDB)]
    API -->|metadados e histórico| PG[(PostgreSQL)]
```

**Ingestão (`POST /ingest`)**
1. Recebe um PDF ou arquivo de texto e extrai o conteúdo.
2. Divide o texto em pedaços de ~2000 caracteres (~500 tokens), com 200 de sobreposição para não perder frases cortadas na fronteira.
3. Gera o embedding de cada pedaço com o `nomic-embed-text`.
4. Grava os vetores e trechos no Chroma e o registro do documento no Postgres.

**Pergunta (`POST /ask`)**
1. Gera o embedding da pergunta.
2. Busca os *k* trechos mais próximos no Chroma (padrão: 4).
3. Monta o prompt com esses trechos e instrui o modelo a responder só com base neles.
4. Grava pergunta, resposta e fontes no Postgres e devolve a resposta com as fontes.

## Arquitetura alvo: ingestão com filas e workers

Na v0 a requisição de ingestão espera o parsing, o chunking e os embeddings terminarem. Com arquivos grandes ou muitos uploads, isso causa timeout e prende a API. A próxima versão separa o recebimento do processamento:

```mermaid
flowchart LR
    U[Cliente] -->|POST /ingest| API[FastAPI]
    API -->|1. salva arquivo e cria job<br/>status = pending| PG[(PostgreSQL)]
    API -->|2. publica job| Q[[Fila]]
    API -->|3. 202 Accepted + job_id| U
    Q --> W1[Worker]
    Q --> W2[Worker]
    W1 & W2 -->|parse, chunk, embed| OL[Ollama]
    W1 & W2 -->|vetores| CH[(ChromaDB)]
    W1 & W2 -->|status = done / failed| PG
    U -->|GET /jobs/id| API
```

O que muda:
- **API responde na hora** com `202 Accepted` e um `job_id`. O cliente acompanha o andamento em `GET /jobs/{id}`.
- **Workers escalam de forma independente** da API. Mais documentos na fila, mais workers.
- **Falhas não se perdem:** retentativas com backoff e uma *dead-letter queue* para jobs que falham repetidamente.
- **Idempotência:** o hash do arquivo evita indexar o mesmo documento duas vezes se um job for reprocessado.
- **Postgres como fonte da verdade** do estado de cada job (`pending`, `processing`, `done`, `failed`).

Candidatos para a fila: Redis (com RQ, Celery ou Arq) pela simplicidade, ou RabbitMQ se for preciso roteamento e garantias de entrega mais fortes. A escolha será registrada num ADR.

## Como rodar

Pré-requisitos: [Ollama](https://ollama.com), Docker e [uv](https://docs.astral.sh/uv/). Pensado para 16 GB de RAM e RTX 3060 (6 GB de VRAM).

```bash
# 1. Modelos locais
ollama pull qwen2.5:7b
ollama pull nomic-embed-text

# 2. Postgres e Chroma
docker compose up -d

# 3. API
uv sync
uv run fastapi dev app.py
```

A documentação interativa fica em `http://localhost:8000/docs`.

```bash
# Indexar um documento
curl -F "file=@documento.pdf" http://localhost:8000/ingest

# Perguntar
curl -X POST http://localhost:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "Como funciona [assunto do documento]?"}'
```

Com pouca VRAM, troque `CHAT_MODEL` em `app.py` por `qwen2.5:3b` ou `llama3.2:3b`.

| Serviço | Porta |
|---|---|
| FastAPI | 8000 |
| ChromaDB | 8001 |
| PostgreSQL | 5432 (usuário, senha e banco: `rag`) |
| Ollama | 11434 |

## Decisões e trade-offs

- **Chroma separado do Postgres.** Facilita trocar o banco vetorial e comparar opções. A alternativa é o `pgvector`, que junta vetores e metadados num só banco e simplifica consistência e backup. Comparar os dois está no roadmap.
- **Chunking por caracteres.** É o mais simples para começar. Divisão por tokens ou por estrutura (títulos, parágrafos) tende a melhorar a recuperação e será medida com avaliação.
- **Modelo local em vez de API paga.** Custo zero e dados sob controle, em troca de qualidade e latência menores que modelos de fronteira. A interface de chamada fica isolada para permitir trocar o provedor.
- **Um arquivo só (`app.py`).** Proposital na v0, para manter o fluxo legível do começo ao fim. A divisão em módulos acompanha a entrada das filas.

## Roadmap

- [x] v0: RAG síncrono local (FastAPI, Ollama, Chroma, Postgres)
- [ ] Ingestão assíncrona com fila, workers, status de job e retentativas
- [ ] Configuração por variáveis de ambiente e estrutura em módulos
- [ ] Avaliação do RAG (conjunto de perguntas de referência, métricas de recuperação e de fidelidade da resposta)
- [ ] Comparação Chroma vs. `pgvector`
- [ ] Observabilidade: logs estruturados, latência por etapa e tokens por resposta
- [ ] Separação por usuário ou tenant, com filtro de metadados na busca
- [ ] ADRs documentando as principais decisões
