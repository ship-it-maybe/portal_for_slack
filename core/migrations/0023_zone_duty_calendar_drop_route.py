import django.db.models.deletion
from django.db import migrations, models


def transfer_route_rules(apps, schema_editor):
    """Carry ROUTE_CALENDAR rules over into Zone.duty_calendar wherever it's unambiguous.

    A ROUTE_CALENDAR rule's conditions are set on form FIELDS, not on domains
    — there's no direct "rule -> domain" correspondence in the general case.
    The unambiguously derivable case: a team has exactly one active domain
    and exactly one active ROUTE_CALENDAR rule with a calendar set — that
    domain gets that calendar. Everything else is logged to the migration
    output and skipped (not failed).

    After the transfer, ALL ROUTE_CALENDAR rules are deleted (their engine
    was removed).
    """
    import logging

    logger = logging.getLogger("core.migrations")

    FormRule = apps.get_model("core", "FormRule")
    Zone = apps.get_model("core", "Zone")
    Team = apps.get_model("core", "Team")

    route_rules = FormRule.objects.filter(action="route_calendar")

    teams_with_route = set(route_rules.values_list("team_id", flat=True))
    for team_id in teams_with_route:
        team_route_rules = list(
            route_rules.filter(team_id=team_id, is_active=True)
            .exclude(target_calendar__isnull=True)
        )
        active_zones = list(Zone.objects.filter(team_id=team_id, is_active=True))
        zones_without_cal = [z for z in active_zones if z.duty_calendar_id is None]

        trigger = (
            Team.objects.filter(pk=team_id)
            .values_list("trigger", flat=True)
            .first()
        )

        if len(team_route_rules) == 1 and len(zones_without_cal) == 1:
            rule = team_route_rules[0]
            zone = zones_without_cal[0]
            zone.duty_calendar_id = rule.target_calendar_id
            zone.save(using=schema_editor.connection.alias, update_fields=["duty_calendar"])
            logger.info(
                "route->zone: team=%s zone=%r linked to calendar id=%s (from rule %r)",
                trigger, zone.name, rule.target_calendar_id, rule.name or rule.pk,
            )
        else:
            logger.warning(
                "route->zone: team=%s skipped (ambiguous): route_rules=%d, "
                "zones_without_calendar=%d — set Zone.duty_calendar manually",
                trigger, len(team_route_rules), len(zones_without_cal),
            )

    deleted, _ = route_rules.delete()
    if deleted:
        logger.info("route->zone: deleted ROUTE_CALENDAR rules: %d", deleted)


def noop_reverse(apps, schema_editor):
    # No reverse transfer: the ROUTE_CALENDAR rules are already deleted, and
    # Zone.duty_calendar gets removed by the RemoveField that reverses the
    # AddField below.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0022_laconic_admin_labels'),
    ]

    operations = [
        migrations.AddField(
            model_name='zone',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='Дежурный по этому домену берётся из этого календаря.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.dutycalendar', verbose_name='Календарь дежурств'),
        ),
        migrations.RunPython(transfer_route_rules, noop_reverse),
    ]
