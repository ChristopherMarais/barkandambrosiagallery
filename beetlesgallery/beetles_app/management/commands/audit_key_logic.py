"""Audit Identification Key categorical splits against active KeyLogicRule constraints."""
import json

from django.core.management.base import BaseCommand, CommandError

from beetlesgallery.beetles_app import knowledge_key_builder


class Command(BaseCommand):
    help = "Audit all Identification Key categorical splits against active KeyLogicRule rules."

    def add_arguments(self, parser):
        parser.add_argument(
            "--scope",
            default="",
            help="Optional taxonomic scope, such as subfamily:Name or genus:Name.",
        )
        parser.add_argument(
            "--sex",
            default="",
            help="Optional sex filter (female or male).",
        )
        parser.add_argument(
            "--source-mode",
            default="all",
            choices=("all", "keys_only"),
            help="Fact source mode to audit (default: all).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=150,
            help="Maximum number of multi-state leads included in the report.",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Exit with a non-zero status if any rule violation is found.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Print the full audit report as JSON.",
        )

    def handle(self, *args, **options):
        report = knowledge_key_builder.audit_key_logic(
            scope=options["scope"],
            sex=options["sex"],
            source_mode=options["source_mode"],
            limit_multi_state=options["limit"],
        )
        if options["as_json"]:
            self.stdout.write(json.dumps(report, indent=2))
        else:
            summary = (
                f"Audited {report['scope_label']}: "
                f"{report['total_categorical_characters']} categorical characters, "
                f"{report['valid_splits']} valid splits, "
                f"{report['suppressed_by_rules']} suppressed by rules, "
                f"{report['multi_state_count']} multi-state leads, "
                f"{report['violation_count']} violations "
                f"({report['active_rule_count']} active rules)."
            )
            style = self.style.ERROR if report["violation_count"] else self.style.SUCCESS
            self.stdout.write(style(summary))
            for item in report["violations"]:
                self.stdout.write(
                    f"  VIOLATION [{item['char_id']}]: "
                    f"{item['lead_a_label']} vs {item['lead_b_label']} "
                    f"({'; '.join(item['reasons'])})"
                )

        if options["strict"] and report["violation_count"] > 0:
            raise CommandError(
                f"Key logic audit failed with {report['violation_count']} rule violation(s)."
            )
