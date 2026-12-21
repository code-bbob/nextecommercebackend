"""Staff alerts on Telegram: a message to your group when an order comes in or a customer cancels one.

Set in .env (several chats can be separated by commas):
    TELEGRAM_BOT_TOKEN=123456:ABC...
    TELEGRAM_CHAT_ID=-1001234567890

Without both, nothing is sent. Messages go out after the order is saved, from a background thread,
so a slow or failing Telegram never delays or breaks checkout. Test with:
    python manage.py telegram setup   (finds your chat id)
    python manage.py telegram test    (sends a test message)
"""
import html
import logging
import os
import threading

import requests
from django.conf import settings
from django.db import transaction

from .delivery import zone_for

log = logging.getLogger(__name__)
API = 'https://api.telegram.org/bot{token}/{method}'


def config():
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip().strip('"\'')
    chats = [c.strip().strip('"\'') for c in os.environ.get('TELEGRAM_CHAT_ID', '').split(',') if c.strip()]
    return token, chats


def enabled():
    token, chats = config()
    return bool(token and chats)


def call(method, token, **payload):
    """One Bot API call. Errors never include the token (it is part of the URL)."""
    try:
        r = requests.post(API.format(token=token, method=method), json=payload, timeout=10)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        return None, f'Could not reach Telegram ({e.__class__.__name__})'
    if not data.get('ok'):
        return None, data.get('description') or f'HTTP {r.status_code}'
    return data.get('result'), None


def send(text, button=None):
    """Send to every configured chat now. Returns a list of error messages (empty when all went out)."""
    token, chats = config()
    if not (token and chats):
        return ['Telegram is not set up: add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env']
    payload = {'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': True}
    if button:
        payload['reply_markup'] = {'inline_keyboard': [[{'text': button[0], 'url': button[1]}]]}
    errors = []
    for chat in chats:
        _, err = call('sendMessage', token, chat_id=chat, **payload)
        if err:
            errors.append(f'chat {chat}: {err}')
            log.warning('Telegram alert not sent to chat %s: %s', chat, err)
    return errors


def send_after_commit(build):
    """Build the message once the order is saved, then send it in the background."""
    if not enabled():
        return

    def fire():
        try:
            text, button = build()
        except Exception:  # an alert must never break an order
            log.exception('Telegram alert could not be built')
            return
        threading.Thread(target=send, args=(text, button), daemon=True).start()

    transaction.on_commit(fire)


# ---------- Messages ----------

esc = lambda s: html.escape(str(s or '').strip())  # noqa: E731


def rs(n):
    """Rs 1,95,167: Nepali/Indian digit grouping."""
    n = int(round(float(n or 0)))
    sign, s = ('-' if n < 0 else ''), str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        s = ','.join(([head] if head else []) + groups) + ',' + tail
    return f'{sign}Rs {s}'


def order_button(order):
    base = (getattr(settings, 'FRONTEND_URL', None) or 'https://dgtech.com.np').strip().strip('"\'').rstrip('/')
    url = f'{base}/admin/orders?order={order.id}'
    # Telegram only accepts public https links on buttons
    return ('Open in admin', url) if url.startswith('https://') and 'localhost' not in url and '127.0.0.1' not in url else None


def customer_lines(d):
    name = ' '.join(filter(None, [d.first_name, d.last_name])).strip() or 'No name'
    place = ', '.join(filter(None, [d.shipping_address, d.tol, d.municipality, d.city]))
    zone = zone_for(d.city, d.municipality)
    lines = [f'👤 {esc(name)}', f'📞 {esc(d.phone_number)}']
    if d.email:
        lines.append(f'✉️ {esc(d.email)}')
    lines.append(f'📍 {esc(place)} <i>({esc(zone["label"])})</i>')
    return lines


def new_order_message(order):
    d = order.delivery
    items = []
    for i in order.order_items.select_related('product', 'color', 'variant'):
        options = ', '.join(filter(None, [i.variant.name if i.variant else '', i.color.name if i.color else '']))
        items.append(
            f'• {esc(i.product.name)}' + (f' <i>({esc(options)})</i>' if options else '') + f' × {i.quantity} = {rs(i.price * i.quantity)}'
        )
    lines = [
        f'🛒 <b>New order #{order.number}</b>',
        f'<b>{rs(d.payment_amount)}</b> · Cash on delivery',
        '',
        *customer_lines(d),
        '',
        *items,
        f'Delivery: {rs(d.shipping_cost)}',
    ]
    if d.bundle_discount:
        lines.append(f'Bundle saving: −{rs(d.bundle_discount)}')
    if d.coupon_code:
        lines.append(f'Coupon {esc(d.coupon_code)}: −{rs(d.discount)}')
    return '\n'.join(lines), order_button(order)


def cancelled_message(order, reason=''):
    d = order.delivery
    lines = [
        f'❌ <b>Order #{order.number} cancelled by the customer</b>',
        f'{rs(d.payment_amount)}',
        '',
        *customer_lines(d),
    ]
    if reason:
        lines += ['', f'Reason: {esc(reason)}']
    return '\n'.join(lines), order_button(order)


def order_placed(order):
    send_after_commit(lambda: new_order_message(order))


def order_cancelled(order, reason=''):
    send_after_commit(lambda: cancelled_message(order, reason))
