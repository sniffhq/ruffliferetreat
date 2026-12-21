"""
normalize_vaccine_names.py
Standardizes misspelled / variant vaccine names on existing records
(e.g. "Bordatella" -> "Bordetella", "DA2PP" -> "DHPP").

Run from the project root on the VPS:
  python normalize_vaccine_names.py           <- preview only
  python normalize_vaccine_names.py --commit  <- save the changes

Run this BEFORE dedup_vaccinations.py, since standardized names can reveal
duplicates that were hidden by different spellings.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import create_app, db
from app.models import VaccinationRecord, Pet, normalize_vaccine_name


def run(commit=False):
    app = create_app()
    with app.app_context():
        changes = []
        for rec in VaccinationRecord.query.all():
            new = normalize_vaccine_name(rec.vaccine_name)
            if new and new != rec.vaccine_name:
                pet = Pet.query.get(rec.pet_id)
                changes.append((rec, new, pet.name if pet else rec.pet_id))

        for rec, new, pet_name in changes:
            print(f'{pet_name}: "{rec.vaccine_name}" -> "{new}"  (id={rec.id})')

        print(f'\nRecords to rename: {len(changes)}')
        if not changes:
            print('Nothing to do.')
            return
        if not commit:
            print('DRY RUN - nothing saved. Re-run with --commit to apply.')
            return
        for rec, new, _ in changes:
            rec.vaccine_name = new
        db.session.commit()
        print('Done. Names standardized.')


if __name__ == '__main__':
    commit = '--commit' in sys.argv
    print('COMMIT MODE\n' if commit else 'DRY RUN - preview only\n')
    run(commit=commit)
