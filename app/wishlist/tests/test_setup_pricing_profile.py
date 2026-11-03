"""Das V2-Profil muss dieselben Preise liefern wie die laufende V1-Engine.

Die 17 Profilfelder sind aus der V1-Konfiguration abgeleitet (Formel
"ceil((duration_minutes-360)/60)*60 + max(0, 2*distance-100)*0.30" sowie den
Regeln fuer Gaestezuschlag und Tontechnik). Die Sollwerte unten sind an der
Produktion nachgemessen, nicht aus dem Code abgeleitet, damit der Test eine
Abweichung beider Engines erkennt und nicht nur deren Uebereinstimmung.
"""
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from wishlist.models import PricingPackage, PricingProfile
from wishlist.pricing_v2.services import _legacy_calculate, calculate_payload


@pytest.fixture
def basis(db):
    call_command('setup_basis_package')
    call_command('setup_pricing_profile')
    package = PricingPackage.objects.get(name='Basis-Paket')
    actor = get_user_model().objects.create_user('profil-staff', is_staff=True)
    return package, actor


def body(package, **overrides):
    payload = {'event_date': '2026-12-08', 'start_time': '18:00', 'end_time': '00:30',
               'guest_count': 70, 'event_type': 'hochzeit', 'package_id': str(package.pk),
               'workflow_id': str(package.workflow_id), 'selected_item_ids': [],
               'with_sound': False, 'distance_km': '19.6', 'discount_percent': '0'}
    payload.update(overrides)
    return payload


# An der Produktion nachgemessene Sollwerte.
CASES = [
    ('70 Gaeste, 6.5 h, 19.6 km, ohne Tontechnik', {}, '730.00'),
    ('70 Gaeste, 6.5 h, 19.6 km, mit Tontechnik', {'with_sound': True}, '810.00'),
    ('100 Gaeste, 5 h, 61.6 km, mit Tontechnik',
     {'guest_count': 100, 'start_time': '19:00', 'end_time': '00:00',
      'distance_km': '61.6', 'with_sound': True}, '756.96'),
    ('50 Gaeste, 6 h, 50 km, ohne Tontechnik',
     {'guest_count': 50, 'start_time': '18:00', 'end_time': '00:00',
      'distance_km': '50'}, '580.00'),
    ('200 Gaeste, 10 h, ohne Anfahrt, ohne Tontechnik',
     {'guest_count': 200, 'start_time': '16:00', 'end_time': '02:00',
      'distance_km': '0'}, '910.00'),
]


@pytest.mark.django_db
def test_command_activates_exactly_one_profile(basis):
    assert PricingProfile.objects.filter(status=PricingProfile.Status.ACTIVE).count() == 1


@pytest.mark.django_db
def test_command_is_idempotent(basis):
    call_command('setup_pricing_profile')
    assert PricingProfile.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize('name,overrides,expected', CASES, ids=[c[0] for c in CASES])
def test_v2_matches_v1_and_the_measured_price(basis, name, overrides, expected):
    package, actor = basis
    payload = body(package, **overrides)
    v1 = _legacy_calculate(dict(payload), None).gross_total
    v2 = calculate_payload(dict(payload), public=False, actor=actor).gross_total
    assert v1 == Decimal(expected), f'V1 weicht vom gemessenen Sollwert ab: {v1}'
    assert v2 == Decimal(expected), f'V2 weicht vom gemessenen Sollwert ab: {v2}'
