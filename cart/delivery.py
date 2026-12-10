"""Delivery zones and charges. The server applies these to every order, whatever the browser sends.

The storefront shows the same table (frontend/lib/delivery.js): change both together.
"""
import re

ZONES = [
    {
        'key': 'valley',
        'label': 'Kathmandu valley',
        'cost': 100,
        'eta_days': (1, 2),
        'places': [
            'kathmandu', 'ktm', 'lalitpur', 'patan', 'bhaktapur', 'kirtipur', 'thimi', 'madhyapur',
            'budhanilkantha', 'tokha', 'tarakeshwar', 'kageshwori', 'manohara', 'gokarneshwar', 'chandragiri',
            'nagarjun', 'dakshinkali', 'shankharapur', 'godawari', 'mahalaxmi', 'changunarayan', 'suryabinayak',
        ],
    },
    {
        'key': 'major',
        'label': 'Pokhara, Butwal and Narayanghat',
        'cost': 170,
        'eta_days': None,
        'places': ['pokhara', 'butwal', 'narayanghat', 'narayangarh', 'bharatpur'],
    },
]
OTHER = {'key': 'other', 'label': 'Other cities', 'cost': 200, 'eta_days': None, 'places': []}


def _words(*parts):
    text = ' '.join(p for p in parts if p).lower()
    return set(re.findall(r'[a-z]+', text))


def zone_for(city=None, municipality=None):
    """The zone for an address. Unknown or empty places fall into 'other cities'."""
    words = _words(city, municipality)
    for zone in ZONES:
        if words & set(zone['places']):
            return zone
    return OTHER
