from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from wishlist.models import PricingProfile
from wishlist.pricing_v2.config import validate_profile_config

# Aus der laufenden V1-Konfiguration abgeleitet. Begruendung je Feld:
#
#   included_hours / extra_hour_rate
#       Formel "max(0, ceil((duration_minutes - 360) / 60)) * 60":
#       360 Minuten inklusive, danach 60 EUR je angefangene Stunde. V2s
#       duration_block rundet ebenfalls auf (ceil), die Semantik ist identisch.
#
#   included_km / km_rate
#       Formel "max(0, 2 * distance - 100) * 0.30" rechnet auf der Hin- und
#       Rueckfahrt. V2s travel_block rechnet auf der einfachen Strecke, deshalb
#       halbierte Freigrenze und doppelter Satz:
#       (distance - 50) * 0.60 == (2 * distance - 100) * 0.30. Auch die Schwelle
#       stimmt: V1 berechnet ab 2*d > 100, V2 ab d > 50.
#
#   guest_tiers
#       Der Gaestezuschlag (+90 EUR ab 51 Gaesten) steckt in V1 in einer Regel,
#       nicht in einer Staffel, und V2 fuehrt dieselbe Regel aus. V2s
#       guest_tiers_block rechnet ausserdem prozentual, kann einen festen Betrag
#       also gar nicht abbilden. Eine neutrale Staffel ueber alle Gaestezahlen
#       haelt den Block wirkungslos; select_tier verlangt eine Abdeckung.
#
#   saturday/sunday/holiday_percent
#       Die Wochenendregel ist im Buchungs-Workflow nicht eingebunden; an der
#       Produktion nachgemessen liefern Samstag, Sonntag und Dienstag denselben
#       Preis. Ein Zuschlag hier wuerde eine Abweichung zu V1 erzeugen.
#
#   setup_minutes / teardown_minutes / setup_teardown_hour_rate
#       In V1 nicht vorhanden.
#
#   rounding_step
#       V1 rundet nicht (756,96 bleibt 756,96). 0 ist unzulaessig, 0.01 ist
#       der kleinste Schritt und damit wirkungslos auf Centbetraege.
#
# Die Felder duration, travel, guest_tiers und rounding sind im Workflow
# "Basis: Buchung" ohnehin nicht als Bloecke enthalten und laufen dort nie.
# validate_profile_config verlangt aber genau diese 17 Schluessel.
CONFIG = {
    'included_hours': '6',
    'extra_hour_rate': '60',
    'setup_minutes': 0,
    'teardown_minutes': 0,
    'setup_teardown_hour_rate': '0',
    'included_km': '50',
    'km_rate': '0.60',
    'saturday_percent': '0',
    'sunday_percent': '0',
    'holiday_percent': '0',
    'holiday_region': 'NW',
    'seasons': [],
    'lead_time_tiers': [],
    'guest_tiers': [{'lower_bound': 0, 'upper_bound': None, 'value': '0'}],
    'minimum_price': '0',
    'rounding_mode': 'nearest',
    'rounding_step': '0.01',
}

NAME = 'Basis (aus V1 abgeleitet)'


class Command(BaseCommand):
    help = ('Aktives Preisprofil fuer die V2-Engine anlegen, abgeleitet aus der '
            'laufenden V1-Konfiguration. Ohne dieses Profil verweigert V2 jede Berechnung.')

    @transaction.atomic
    def handle(self, *args, **options):
        active = PricingProfile.objects.filter(status=PricingProfile.Status.ACTIVE).first()
        if active:
            self.stdout.write(f'Profil #{active.pk} {active.name!r} ist bereits aktiv; '
                              f'bestehende Werte bleiben unveraendert.')
            return
        try:
            validate_profile_config(CONFIG)
        except Exception as exc:
            raise CommandError(f'Profilkonfiguration ist ungueltig: {exc}') from exc
        version = (PricingProfile.objects.filter(name=NAME)
                   .order_by('-version').values_list('version', flat=True).first() or 0) + 1
        profile = PricingProfile.objects.create(
            name=NAME, version=version, status=PricingProfile.Status.ACTIVE,
            valid_from=timezone.now(), config_json=CONFIG)
        self.stdout.write(f'Preisprofil #{profile.pk} {NAME!r} v{version} aktiviert. '
                          f'V2 ist damit berechnungsfaehig.')
