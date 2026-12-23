"""Idempotent additive DB initialization; no embeddings or other paid API calls."""
from personal_pdf import init_personal_pdf
from accounts import init_tables, init_master_key, master_cipher
from question_generator import init_questions
from question_refiner import init_refinements
from rag_question_generator import init_tables as init_rag
from vector_store import db_connect, init_db, load_env
from weak_question_generator import init_weak_tables

def main():
    load_env()
    with db_connect() as conn:
        init_db(conn)
        init_questions(conn)
        init_refinements(conn)
        init_rag(conn)
        init_weak_tables(conn)
        init_tables(conn)
        init_personal_pdf(conn)
        existing = conn.execute("SELECT 1 FROM recallforge.web_accounts WHERE encrypted_key IS NOT NULL LIMIT 1").fetchone()
        if existing:
            master_cipher()  # Do not rotate the encrypted-key master secret.
        else:
            init_master_key()
    print("RecallForge DB schema ready. No existing study records deleted.")

if __name__ == "__main__":
    main()
