import io
import ollama
import chromadb
import psycopg
from fastapi import FastAPI, UploadFile
from pydantic import BaseModel
from pypdf import PdfReader

CHAT_MODEL = "qwen2.5:7b"
EMBED_MODEL = "nomic-embed-text"
PG_URL = "postgresql://rag:rag@localhost:5432/rag"

app = FastAPI()
chroma = chromadb.HttpClient(host="localhost", port=8001)
collection = chroma.get_or_create_collection("docs")
db = psycopg.connect(PG_URL, autocommit=True)
db.execute("""
    CREATE TABLE IF NOT EXISTS documents (id SERIAL PRIMARY KEY, filename TEXT, chunks INT, created_at TIMESTAMPTZ DEFAULT now());
    CREATE TABLE IF NOT EXISTS questions (id SERIAL PRIMARY KEY, question TEXT, answer TEXT, sources TEXT[], created_at TIMESTAMPTZ DEFAULT now());
""")


def read_text(file: UploadFile) -> str:
    data = file.file.read()
    if file.filename:
        if file.filename.lower().endswith(".pdf"):
            return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)

    return data.decode("utf-8", errors="ignore")


def split(text: str, size: int = 2000, overlap: int = 200) -> list[str]:
    chunks = []
    step = size - overlap

    # Os inícios dos pedaços ficam em 0, 1800, 3600, 5400...
    # Como o passo (1800) é menor que o tamanho (2000), cada pedaço repete
    # os últimos 200 caracteres do anterior. Essa sobreposição evita que
    # uma frase cortada no meio se perca entre dois pedaços.
    for start in range(0, len(text), step):
        end = start + size
        chunk = text[start:end]

        if chunk.strip() == "":
            continue

        chunks.append(chunk)

    # Exemplo com texto de 5000 caracteres:
    #   pedaço 1: text[0:2000]
    #   pedaço 2: text[1800:3800]
    #   pedaço 3: text[3600:5000]   (último, menor que 2000)
    return chunks


def embed(texts: list[str]) -> list[list[float]]:
    return ollama.embed(model=EMBED_MODEL, input=texts).embeddings


@app.post("/ingest")
def ingest(file: UploadFile):
    chunks = split(read_text(file))
    doc_id = db.execute("INSERT INTO documents (filename, chunks) VALUES (%s, %s) RETURNING id",
                        (file.filename, len(chunks))).fetchone()[0]
    collection.add(
        ids=[f"{doc_id}-{i}" for i in range(len(chunks))],
        documents=chunks,
        embeddings=embed(chunks),
        metadatas=[{"doc_id": doc_id, "filename": file.filename}] * len(chunks),
    )
    return {"doc_id": doc_id, "chunks": len(chunks)}


class Question(BaseModel):
    question: str
    k: int = 4


@app.post("/ask")
def ask(q: Question):
    hits = collection.query(query_embeddings=embed([q.question]), n_results=q.k)
    context = "\n\n---\n\n".join(hits["documents"][0])
    sources = sorted({m["filename"] for m in hits["metadatas"][0]})
    prompt = (
        "Responda em português usando apenas o contexto abaixo. "
        "Se a resposta não estiver no contexto, diga que não sabe.\n\n"
        f"Contexto:\n{context}\n\nPergunta: {q.question}"
    )

    print(prompt)

    answer = ollama.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": prompt}]).message.content
    db.execute("INSERT INTO questions (question, answer, sources) VALUES (%s, %s, %s)", (q.question, answer, sources))
    return {"answer": answer, "sources": sources}
