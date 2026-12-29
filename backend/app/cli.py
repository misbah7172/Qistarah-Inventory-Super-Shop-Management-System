"""Administrative CLI commands (e.g. initial admin creation)."""

import argparse

from app.core.database import SessionLocal
from app.domain.permissions import SUPER_ADMIN
from app.services.auth_service import create_user


def main() -> None:
    parser = argparse.ArgumentParser(description="Qistarah Inventory CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    admin_cmd = subparsers.add_parser("create-admin", help="Create an admin user")
    admin_cmd.add_argument("--username", required=True)
    admin_cmd.add_argument("--email", required=True)
    admin_cmd.add_argument("--full-name", required=True)
    admin_cmd.add_argument("--password", required=True)
    admin_cmd.add_argument(
        "--no-force-password-change",
        action="store_true",
        help="Do not ask for a new password at the first sign-in",
    )

    rec_cmd = subparsers.add_parser(
        "run-recurring",
        help="Generate DRAFT documents for due recurring templates (schedule daily)",
    )
    rec_cmd.add_argument("--as-of", default=None, help="YYYY-MM-DD (default: today)")

    args = parser.parse_args()
    if args.command == "run-recurring":
        from datetime import date

        from app.services.recurring_service import run_due_templates

        with SessionLocal() as db:
            result = run_due_templates(
                db,
                as_of=date.fromisoformat(args.as_of) if args.as_of else None,
                actor_id=None,
                actor_role=None,
            )
        for run in result.generated:
            print(
                f"Created draft {run.document_type} {run.document_number} "
                f"for '{run.template_name}' ({run.scheduled_date})"
            )
        for err in result.errors:
            print(f"ERROR '{err.template_name}' ({err.scheduled_date}): {err.error}")
        print(f"{len(result.generated)} draft(s) created, {len(result.errors)} error(s)")
        return
    if args.command == "create-admin":
        with SessionLocal() as db:
            user = create_user(
                db,
                username=args.username,
                email=args.email,
                full_name=args.full_name,
                password=args.password,
                role_code=SUPER_ADMIN,
                actor_id=None,
                must_change_password=not args.no_force_password_change,
            )
            print(f"Created admin user {user.username} ({user.id})")


if __name__ == "__main__":
    main()
