"""Private execution input, not used in public job summaries."""
def migrate_image_execution_payloads(conn):
    conn.execute("""
        CREATE TABLE image_execution_payloads (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            payload_json TEXT NOT NULL
        )
    """)
