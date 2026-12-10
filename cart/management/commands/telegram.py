"""Set up and test the Telegram order alerts.

    python manage.py telegram setup   check the bot token and list the chats the bot has been added to
    python manage.py telegram test    send your latest order to the configured chat(s), as a sample
"""
from django.core.management.base import BaseCommand, CommandError

from cart import notify
from cart.models import Order


class Command(BaseCommand):
    help = 'Set up (find chat ids) and test the Telegram order alerts.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['setup', 'test'])

    def handle(self, *args, action, **options):
        token, chats = notify.config()
        if not token:
            raise CommandError('Add TELEGRAM_BOT_TOKEN=<token from @BotFather> to .env first, then restart.')
        me, err = notify.call('getMe', token)
        if err:
            raise CommandError(f'The bot token was rejected: {err}. Copy it again from @BotFather.')
        self.stdout.write(f'Bot: @{me["username"]} ({me["first_name"]})')
        getattr(self, action)(token, chats)

    def setup(self, token, chats):
        updates, err = notify.call('getUpdates', token, allowed_updates=['message', 'my_chat_member'])
        if err:
            raise CommandError(f'Could not read the bot\'s messages: {err}')
        found = {}
        for u in updates or []:
            chat = (u.get('message') or u.get('my_chat_member') or {}).get('chat')
            if chat:
                found[chat['id']] = chat.get('title') or ' '.join(filter(None, [chat.get('first_name'), chat.get('last_name')])) or chat.get('username') or ''
        if not found:
            self.stdout.write(self.style.WARNING(
                'No chats yet. Add the bot to your staff group (or message it directly), send any message there, then run this again.'
            ))
            return
        self.stdout.write('Chats this bot can post to:')
        for chat_id, title in found.items():
            mark = '  (already set)' if str(chat_id) in chats else ''
            self.stdout.write(f'  {chat_id}   {title}{mark}')
        if not chats:
            self.stdout.write(self.style.SUCCESS(
                '\nPut the one you want in .env as TELEGRAM_CHAT_ID=<id> (group ids start with a minus sign), '
                'restart the backend, then run: python manage.py telegram test'
            ))

    def test(self, token, chats):
        if not chats:
            raise CommandError('Add TELEGRAM_CHAT_ID to .env first. Run "python manage.py telegram setup" to find it.')
        order = Order.objects.filter(delivery__isnull=False).order_by('-created_at').first()
        if order:
            text, button = notify.new_order_message(order)
            text = '🧪 <i>Test: this is how a new order will look</i>\n\n' + text
        else:
            text, button = '🧪 Test message: order alerts are working.', None
        errors = notify.send(text, button)
        if errors:
            raise CommandError('Not sent: ' + '; '.join(errors))
        self.stdout.write(self.style.SUCCESS(f'Sent to {len(chats)} chat(s). Check Telegram.'))
