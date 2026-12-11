"""
python manage.py seed_website            FAQs and legal pages (drafts to review in admin)
python manage.py seed_website --demo     + sample contact details, outlets, advisories and
                                           two weeks of sample trips on the real routes (local only)

Only fills empty tables, so it never overwrites what staff have edited.
"""
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from api.models import FerryBoat, Ticket, Trip
from website.models import (FAQ, Advisory, ContactInfo, LegalPage, LegalSection, Outlet, OutletHours, Port)
from website.services import system_account

REGULAR_FARE_TEXT = f'The regular fare is ₱{Ticket.BASE_FARE:,.2f} per passenger, one way.'

FAQS = {
    'booking': [
        ('Which payment methods can I use?', 'Online you can pay with GCash, Maya, or a Visa or Mastercard credit/debit card. At our port terminals and ticket outlets you can also pay in cash.'),
        ('Do I need to print my e-ticket?', 'No. Show the QR code on your phone at the gate. A printed copy works too.'),
        ('Can I change my trip after booking?', 'Contact us at least 24 hours before departure. Changes depend on seat availability on the new trip.'),
        ('I paid but didn’t get my e-ticket. What do I do?', 'Check your spam folder first. You can also open your e-tickets any time from Find my booking with your booking reference and the email or mobile number you booked with.'),
    ],
    'fares': [
        ('How much is the fare?', REGULAR_FARE_TEXT),
        ('Who gets a discount?', 'Students and senior citizens get 20% off, children aged 4–10 get 50% off, and infants aged 1–3 ride free.'),
        ('What ID do seniors and students need?', 'A senior citizen (OSCA) ID, or a school ID valid for the current term. Without it, the discount is charged at boarding.'),
    ],
    'baggage': [
        ('How much baggage can I bring?', 'Each passenger can bring 7 kg of baggage for free.'),
        ('What if my bag is over 7 kg?', 'Excess baggage is ₱50.00 per kg. It is weighed and paid at the port before boarding.'),
        ('Are there items I can’t bring?', 'Flammable items, firearms and anything banned by the Philippine Coast Guard.'),
    ],
    'boarding': [
        ('When should I arrive?', 'At least 30 minutes before departure. Boarding closes 10 minutes before the boat leaves.'),
        ('Which ID should I bring?', 'Any valid government ID with your photo. Children and infants travel with an adult.'),
        ('How is my ticket checked?', 'Port staff scan the QR code on your e-ticket at the gate.'),
    ],
    'weather': [
        ('What happens if my trip is suspended due to weather?', 'When the Philippine Coast Guard suspends sea travel, your trip is cancelled. You can rebook for free or ask for a full refund.'),
        ('How will I know if my trip is suspended?', 'We post a travel advisory on this site. Open Find my booking to see whether your trip is affected.'),
        ('How long do refunds take?', 'Refunds go back to the payment method you used, usually within 7–14 banking days.'),
    ],
    'safety': [
        ('Where are the life jackets?', 'Under every seat. The crew shows how to wear them before departure.'),
        ('How many passengers ride each boat?', 'Only as many as the boat has numbered seats. Every passenger has a seat.'),
        ('What should I do if I feel seasick?', 'Tell a crew member. Sit near the middle of the boat and look at the horizon.'),
    ],
}

LEGAL = {
    'terms': ('Terms & conditions',
              'These terms apply to every ticket bought from KCQ Express, online, at our port terminals or at our ticket outlets. Please read them before you book.',
              [
                  ('Booking and payment', ['A booking is confirmed once payment is received and an e-ticket is issued to the contact email.', 'Fares are in Philippine pesos and include applicable taxes and terminal fees unless stated otherwise.']),
                  ('Fares and discounts', [f'{REGULAR_FARE_TEXT} Students and senior citizens receive 20% off, children aged 4–10 receive 50% off, and infants aged 1–3 travel free.', 'Discounted passengers must show a valid ID at boarding. Without it, the regular fare is charged.']),
                  ('Baggage', ['Each passenger may bring 7 kg of baggage free of charge. Excess baggage is charged at ₱50.00 per kg at the port.']),
                  ('Boarding', ['Passengers should arrive at least 30 minutes before departure with a valid photo ID. Boarding closes 10 minutes before departure.', 'Each e-ticket is valid for one passenger, one trip and one numbered seat.']),
                  ('Changes and cancellations', ['Requests to change a trip must be made at least 24 hours before departure and depend on seat availability.']),
                  ('Weather suspensions', ['When the Philippine Coast Guard suspends sea travel, affected trips are cancelled. Passengers may rebook for free or request a full refund.']),
                  ('Refunds', ['Approved refunds are returned to the original payment method, usually within 7–14 banking days.']),
                  ('Contact', ['For questions about these terms, see the Contact Us page.']),
              ]),
    'refund': ('Refund policy',
               'When you can get your money back, how to ask, and how long it takes.',
               [
                   ('Weather suspensions and cancellations', ['If the Philippine Coast Guard suspends sea travel, or KCQ Express cancels a trip, you can choose a free rebooking or a full refund of the fare.']),
                   ('Changes you ask for', ['Ask at least 24 hours before departure to move to another trip. Changes depend on seat availability on the new trip.']),
                   ('How to ask for a refund', ['Open Find my booking with your booking reference and the email or mobile number you booked with, then choose Request a refund. You can also call or message us.']),
                   ('How long refunds take', ['Approved refunds go back to the payment method you used (GCash, Maya or card), usually within 7–14 banking days.']),
                   ('Contact', ['For refund questions, see the Contact Us page.']),
               ]),
    'privacy': ('Privacy notice',
                'How KCQ Express collects, uses and protects passenger information, as required by the Data Privacy Act of 2012 (Republic Act No. 10173).',
                [
                    ('What we collect', ['Each passenger’s full name and passenger type, plus the contact person’s email address and mobile number.', 'We don’t keep copies of IDs. Staff only look at them at boarding.']),
                    ('Why we use it', ['To issue e-tickets, assign seats, check tickets at the gate, and tell you about suspensions or delays.', 'To prepare the passenger manifest that sea-travel rules require for every trip.']),
                    ('Payments', ['GCash, Maya and card payments are handled by our payment provider. KCQ Express never sees or stores your card number or wallet PIN.']),
                    ('How long we keep it', ['Booking details are kept only as long as the law requires for passenger manifests and accounting records, then deleted.']),
                    ('Your rights', ['Under the Data Privacy Act of 2012 you can ask to see, correct or delete your information, and you can complain to the National Privacy Commission.']),
                    ('Contact our Data Protection Officer', ['See the Contact Us page.']),
                ]),
}


class Command(BaseCommand):
    help = 'Fill the passenger website content (FAQs, legal pages); --demo adds sample data for local testing.'

    def add_arguments(self, parser):
        parser.add_argument('--demo', action='store_true',
                            help='Also add sample contact details, outlets, advisories and trips (DEBUG only).')

    def handle(self, *args, **options):
        if not FAQ.objects.exists():
            for category, items in FAQS.items():
                for order, (q, a) in enumerate(items):
                    FAQ.objects.create(category=category, question=q, answer=a, order=order)
            self.stdout.write('Added FAQs.')
        for slug, (title, intro, sections) in LEGAL.items():
            page, created = LegalPage.objects.get_or_create(slug=slug, defaults={'title': title, 'intro': intro})
            if created:
                for order, (heading, paragraphs) in enumerate(sections):
                    LegalSection.objects.create(page=page, heading=heading, body='\n\n'.join(paragraphs), order=order)
                self.stdout.write(f'Added {title}.')

        if not options['demo']:
            self.stdout.write(self.style.SUCCESS('Done. Review the FAQ and legal text in Django admin before going live.'))
            return
        if not settings.DEBUG:
            raise CommandError('--demo adds fake trips and contact details. It only runs with DEBUG on.')
        self.seed_demo()
        self.stdout.write(self.style.SUCCESS('Demo data added.'))

    def seed_demo(self):
        # The real KCQ Express routes. Departure times below are samples.
        for name, location in [('Camotes', 'Leyte'), ('Ormoc', 'Ormoc City, Leyte'),
                               ('Silad', 'Villaba, Leyte'), ('Bokok', 'Cebu')]:
            Port.objects.get_or_create(name=name, defaults={'location': location})
        if not ContactInfo.objects.exists():
            ContactInfo.objects.create(
                mobile='0975 252 0515', email='kcqexpressbusiness@gmail.com',
                weekday_hours='Mon–Sat · 7:00 AM – 7:00 PM', holiday_hours='Sundays and holidays · 8:00 AM – 5:00 PM',
                facebook_url='https://www.facebook.com/profile.php?id=100065180012706',
                office_address='Sample address, Ormoc City, Leyte',
                office_hours='Mon–Fri · 8:00 AM – 5:00 PM',
            )
        if not Outlet.objects.exists():
            daily = lambda o, c: [(d, o, c) for d in range(7)]  # noqa: E731
            for order, (name, kind, address, phone, hours) in enumerate([
                ('Ormoc Port Passenger Terminal (sample)', Outlet.PORT_TERMINAL, 'Ormoc City Port, Ormoc City, Leyte',
                 '0917 000 0001', daily(time(4, 0), time(19, 0))),
                ('Camotes Port Terminal (sample)', Outlet.PORT_TERMINAL, 'Camotes, Leyte',
                 '0917 000 0002', daily(time(4, 30), time(18, 30))),
                ('Silad Port Terminal (sample)', Outlet.PORT_TERMINAL, 'Silad, Villaba, Leyte',
                 '0917 000 0003', daily(time(5, 0), time(17, 0))),
                ('Bokok Port Terminal (sample)', Outlet.PORT_TERMINAL, 'Bokok, Cebu',
                 '0917 000 0004', daily(time(5, 0), time(17, 0))),
                ('KCQ Express Ticket Outlet · Ormoc City (sample)', Outlet.TICKET_OUTLET, 'Ormoc City, Leyte',
                 '0917 000 0005', [(d, time(8, 0), time(18, 0)) for d in range(6)] + [(6, None, None)]),
            ]):
                outlet = Outlet.objects.create(name=name, kind=kind, address=address, phone=phone, order=order)
                for day, opens, closes in hours:
                    OutletHours.objects.create(outlet=outlet, day=day, opens=opens, closes=closes,
                                               closed=opens is None)

        system = system_account()
        boat = FerryBoat.objects.order_by('id').first() or FerryBoat.objects.create(name='KCQ Express 1', capacity=40)
        today = timezone.localdate()
        if not Trip.objects.filter(departure_time__gt=timezone.now()).exists():
            schedule = (
                [('Camotes', 'Ormoc', t, 2) for t in (time(6, 0), time(10, 0), time(14, 0))]
                + [('Ormoc', 'Camotes', t, 2) for t in (time(8, 30), time(12, 30), time(16, 30))]
                + [('Silad', 'Bokok', t, 3) for t in (time(7, 0), time(13, 0))]
                + [('Bokok', 'Silad', t, 3) for t in (time(10, 30), time(16, 30))]
            )
            for offset in range(14):
                day = today + timedelta(days=offset)
                for origin, destination, at, hours in schedule:
                    dep = timezone.make_aware(datetime.combine(day, at))
                    Trip.objects.create(ferry_boat=boat, origin=origin, destination=destination,
                                        departure_time=dep, arrival_time=dep + timedelta(hours=hours),
                                        available_seats=40, created_by=system)
            self.stdout.write('Added 14 days of sample trips: Camotes <-> Ormoc and Silad <-> Bokok.')

        if not Advisory.objects.exists():
            tomorrow = today + timedelta(days=1)
            suspended = Advisory.objects.create(
                title='Afternoon Silad to Bokok trip suspended tomorrow (sample)', severity=Advisory.SUSPENDED,
                affected_routes='Silad → Bokok',
                summary='The 1:00 PM trip from Silad is suspended due to rough seas. Affected passengers can rebook for free or request a refund.',
                details='The Philippine Coast Guard raised a gale warning. Small-boat trips on this route are on hold until it is lifted.',
                what_to_do='Rebook for free on any trip in the next 30 days.\nOr ask for a full refund to the payment method you used.',
                next_update='Next update by 12:00 PM.', show_banner=True,
            )
            suspended.trips.set(Trip.objects.filter(origin='Silad', departure_time__date=tomorrow,
                                                    departure_time__time__gte=time(12, 0)))
            Advisory.objects.create(
                title='Holiday schedule for Christmas and New Year (sample)', severity=Advisory.INFO,
                affected_routes='All routes',
                summary='Last trips leave at 3:00 PM on Dec 24 and Dec 31. Regular schedules resume the next day.',
                what_to_do='Book early. Holiday trips sell out fast.',
            )
