import unicodedata

from .models import Book, Shelf, natural_sort_key


CDD_RULES = (
    (('teologia', 'biblia', 'religiao', 'cristianismo', 'espiritualidade', 'igreja'), '230'),
    (('filosofia', 'etica', 'logica'), '100'),
    (('psicologia',), '150'),
    (('educacao', 'escola', 'ensino'), '370'),
    (('economia', 'financa', 'administracao', 'negocio'), '330'),
    (('direito', 'juridico', 'lei'), '340'),
    (('matematica', 'estatistica'), '510'),
    (('ciencia', 'fisica', 'quimica', 'biologia'), '500'),
    (('tecnologia', 'informatica', 'computador', 'engenharia'), '600'),
    (('saude', 'medicina', 'enfermagem'), '610'),
    (('musica', 'canto', 'louvor'), '780'),
    (('arte', 'pintura', 'escultura', 'fotografia'), '700'),
    (('literatura', 'romance', 'ficcao', 'poesia', 'novela'), '800'),
    (('historia', 'historico'), '900'),
    (('geografia', 'mapa'), '910'),
    (('biografia', 'memorias', 'vida'), '920'),
    (('idioma', 'lingua', 'gramatica', 'ingles'), '400'),
)


def normalize_text(value):
    text = unicodedata.normalize('NFKD', value or '')
    return ''.join(char for char in text if not unicodedata.combining(char)).casefold()


def cdd_for_subject(subject):
    text = normalize_text(subject).strip()
    if len(text) == 3 and text.isdigit():
        return text
    for keywords, code in CDD_RULES:
        if any(keyword in text for keyword in keywords):
            return code
    return '000'


def cutter_for_authors(authors):
    first_author = (authors or '').split(';', 1)[0].strip()
    if ',' in first_author:
        surname = first_author.split(',', 1)[0].strip()
    else:
        parts = [
            part for part in first_author.split()
            if part.casefold().rstrip('.') not in ('jr', 'filho', 'neto', 'sobrinho')
        ]
        surname = parts[-1] if parts else ''
    cleaned = ''.join(
        char for char in normalize_text(surname)
        if 'a' <= char <= 'z'
    )
    if not cleaned:
        return 'A00'
    number = sum(ord(char) - 96 for char in cleaned[1:4]) % 100
    return f'{cleaned[0].upper()}{number:02d}'


def choose_shelf(church, shelf_id, classification):
    if shelf_id:
        shelf = Shelf.objects.filter(id=shelf_id, church=church).first()
        if shelf is not None:
            return shelf, 'estante informada no pedido'

    recent = Book.objects.filter(
        church=church, shelf__isnull=False,
    ).select_related('shelf').order_by('-created_at', '-id')
    compatible = recent.filter(classification__startswith=classification[:1]).first()
    if compatible is not None:
        return compatible.shelf, 'última estante usada com CDD compatível'
    last = recent.first()
    if last is not None:
        return last.shelf, 'última estante usada'
    shelf = Shelf.objects.filter(
        church=church, is_active=True,
    ).order_by('room', 'bookcase', 'shelf', 'code').first()
    if shelf is not None:
        return shelf, 'primeira estante ativa'
    return None, 'nenhuma estante cadastrada'


def insertion_position(shelf, call_number, title):
    target = natural_sort_key(f'{call_number} {title}'.strip())
    position = 1
    books = Book.objects.filter(shelf=shelf).only('call_number', 'title')
    for book in books:
        current = natural_sort_key(f'{book.call_number} {book.title}'.strip())
        if current > target:
            break
        position += 1
    return position


def suggest_order(payload, church):
    subject = (payload.get('subject') or '').strip()
    title = (payload.get('title') or '').strip()
    authors = (payload.get('authors') or '').strip()
    classification = (payload.get('classification') or '').strip() or cdd_for_subject(subject)
    cutter = (payload.get('cutter') or '').strip() or cutter_for_authors(authors)
    call_number = f'{classification} {cutter}'.strip()
    shelf, shelf_reason = choose_shelf(
        church, payload.get('shelf'), classification,
    )
    shelf_position = insertion_position(shelf, call_number, title) if shelf else 0
    reason = (
        f'CDD inferido do assunto; cutter do sobrenome do autor; {shelf_reason}.'
    )
    return {
        'classification': classification,
        'cutter': cutter,
        'call_number': call_number,
        'shelf': shelf.id if shelf else None,
        'shelf_name': shelf.name if shelf else None,
        'shelf_position': shelf_position,
        'reason': reason,
        'natural_sort_key': natural_sort_key(call_number),
    }
