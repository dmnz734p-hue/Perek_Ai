import unittest
from email.message import EmailMessage

from perekup.alert_mail import listing_alerts


def mail(html, plain=None):
    msg = EmailMessage()
    if plain:
        msg.set_content(plain)
        msg.add_alternative(html, subtype='html')
    else:
        msg.set_content(html, subtype='html')
    return msg.as_bytes()


class AlertMailTests(unittest.TestCase):
    def test_exact_origins_and_strip_tracking(self):
        html = ('<a href="https://auto.ru/cars/used/sale/honda/civic/1160000001-aabbccdd/?utm=mail">Honda</a>'
                '<a href="https://auto.drom.ru/volzhskiy/honda/civic/123456789.html?foo=secret">Дром</a>'
                '<img src="https://auto.ru/cars/used/sale/honda/civic/1160000002-aabbccdd/">')
        alerts = listing_alerts(mail(html), 'auto.ru')
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].listing_id, '1160000001')
        self.assertEqual(alerts[0].url, 'https://auto.ru/cars/used/sale/honda/civic/1160000001-aabbccdd/')
        self.assertEqual(listing_alerts(mail(html), 'drom')[0].listing_id, '123456789')

    def test_dedup_text_html_and_ignore_attachments(self):
        url = 'https://auto.drom.ru/volzhskiy/honda/civic/123456789.html'
        msg = EmailMessage()
        msg.set_content(url)
        msg.add_alternative(f'<a href="{url}?x=1">Honda</a>', subtype='html')
        msg.add_attachment(b'https://auto.drom.ru/volgograd/honda/civic/987654321.html',
                           maintype='text', subtype='plain', filename='notes.txt')
        self.assertEqual([x.listing_id for x in listing_alerts(msg.as_bytes(), 'drom')], ['123456789'])

    def test_wrong_or_unsafe_links(self):
        bad = ('https://auto.ru.evil.test/cars/used/sale/honda/civic/1160000001-aabbccdd/ '
               'https://auto.ru@evil.test/cars/used/sale/honda/civic/1160000001-aabbccdd/ '
               'https://evil@auto.ru/cars/used/sale/honda/civic/1160000001-aabbccdd/ '
               'https://auto.ru:443/cars/used/sale/honda/civic/1160000001-aabbccdd/ '
               'http://auto.ru/cars/used/sale/honda/civic/1160000001-aabbccdd/')
        self.assertEqual(listing_alerts(mail('<p>ignored text</p>', bad), 'auto.ru'), [])
        with self.assertRaises(ValueError):
            listing_alerts(b'From: any@example.org', 'unknown')
