"""Operator-only recovery for an interrupted apply."""
import argparse
import os
import sys
from uuid import UUID

from xgpu_infra.postgres import PostgresInventoryStore
from xgpu_infra.tfstate import Backend


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["export", "acknowledge"])
    parser.add_argument("run", type=UUID)
    args = parser.parse_args()
    store = PostgresInventoryStore(os.environ["XGPU_INFRA_DSN"])
    backend = Backend(store.state_connection, os.environ["XGPU_TF_CONFIG_FILE"])
    with store.state_connection() as db:
        row = db.execute("""SELECT rescue FROM tf_runs WHERE id=%s AND status='UNCERTAIN'
                            FOR UPDATE""", (args.run,)).fetchone()
        if not row:
            parser.error("Expected an uncertain run")
        if args.command == "export":
            if not row[0] or sys.stdout.isatty():
                parser.error("Rescue missing or output not redirected")
            raw = row[0]
            sys.stdout.buffer.write(backend.objects.cipher.decrypt(raw[:12], raw[12:], args.run.bytes))
        else:
            db.execute("""UPDATE tf_runs SET status='RECONCILED', events=events||' > OPERATOR_ACK'
                          WHERE id=%s""", (args.run,))


if __name__ == "__main__":
    main()
