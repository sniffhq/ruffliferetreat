from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from app import db
from app.models import Pet, Appointment, ServiceType, VaccinationRecord, Boarding
from werkzeug.utils import secure_filename
from datetime import datetime
import os
import logging
from app.audit_service import audit

logger = logging.getLogger(__name__)

bp = Blueprint('customer', __name__, url_prefix='/customer')

# ── Waiver gate ──────────────────────────────────────────────────────────────
# Endpoints that do NOT require the waiver to be signed yet
_WAIVER_EXEMPT = {'customer.waiver', 'customer.onboarding', 'static'}

@bp.before_request
def require_waiver():
    """Redirect logged-in customers to the waiver page if they haven't signed."""
    if not current_user.is_authenticated:
        return
    if current_user.role != 'customer':
        return
    if request.endpoint in _WAIVER_EXEMPT:
        return
    if not getattr(current_user, 'waiver_accepted', False):
        return redirect(url_for('customer.waiver'))
# ─────────────────────────────────────────────────────────────────────────────

def allowed_file(filename):
    ALLOWED_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg', 'gif'}
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@bp.route('/waiver', methods=['GET', 'POST'])
@login_required
def waiver():
    """Show the waiver to customers who haven't yet signed it."""
    # Already signed — nothing to do
    if getattr(current_user, 'waiver_accepted', False):
        return redirect(url_for('customer.dashboard'))

    if request.method == 'POST':
        end_of_life = request.form.get('waiver_end_of_life_wishes', '').strip()
        if (request.form.get('waiver_accepted') == '1'
                and request.form.get('waiver_emergency_cohousing') == '1'
                and request.form.get('waiver_senior_ack') == '1'
                and end_of_life):
            current_user.waiver_accepted             = True
            current_user.waiver_accepted_at          = datetime.now()
            current_user.waiver_emergency_cohousing  = True
            current_user.waiver_end_of_life_wishes   = end_of_life
            current_user.waiver_senior_ack           = True
            db.session.commit()
            flash('Thank you for signing the waiver! Welcome to Ruff Life Retreat.', 'success')
            return redirect(url_for('customer.dashboard'))
        flash('Please complete all acknowledgments before continuing.', 'warning')

    return render_template('customer/waiver.html')


@bp.route('/onboarding', methods=['GET', 'POST'])
@login_required
def onboarding():
    if current_user.onboarding_complete:
        return redirect(url_for('customer.dashboard'))
    
    if request.method == 'POST':
        try:
            # Update user profile
            current_user.address = request.form.get('address')
            current_user.city = request.form.get('city')
            current_user.state = request.form.get('state')
            current_user.zip_code = request.form.get('zip_code')
            current_user.emergency_contact_name = request.form.get('emergency_contact_name')
            current_user.emergency_contact_phone = request.form.get('emergency_contact_phone')
            current_user.how_heard = request.form.get('how_heard')
            current_user.preferences = request.form.get('preferences')
            
            # Create pet
            pet = Pet(
                user_id=current_user.id,
                name=request.form.get('pet_name'),
                breed=request.form.get('pet_breed'),
                age=request.form.get('pet_age'),
                weight=request.form.get('pet_weight'),
                gender=request.form.get('pet_gender'),
                spayed_neutered=request.form.get('spayed_neutered') == 'yes',
                microchipped=request.form.get('microchipped') == 'yes',
                microchip_number=request.form.get('microchip_number'),
                vet_name=request.form.get('vet_name'),
                vet_phone=request.form.get('vet_phone'),
                medical_notes=request.form.get('pet_medical_notes')
            )
            
            # Handle pet photo upload
            if 'pet_photo' in request.files:
                file = request.files['pet_photo']
                if file and file.filename and allowed_file(file.filename):
                    filename = secure_filename(f"pet_{current_user.id}_{pet.name}_{file.filename}")
                    filepath = os.path.join('app/static/uploads', filename)
                    file.save(filepath)
                    pet.photo_path = filename
            
            db.session.add(pet)
            db.session.flush()  # Flush to get pet.id without committing

            # Additional pets (from "Add Another Pet" buttons)
            extra_names   = request.form.getlist('extra_pet_name[]')
            extra_breeds  = request.form.getlist('extra_pet_breed[]')
            extra_ages    = request.form.getlist('extra_pet_age[]')
            extra_weights = request.form.getlist('extra_pet_weight[]')
            extra_genders = request.form.getlist('extra_pet_gender[]')
            extra_spayed  = request.form.getlist('extra_spayed_neutered[]')

            for i, extra_name in enumerate(extra_names):
                if not extra_name.strip():
                    continue
                extra_pet = Pet(
                    user_id       = current_user.id,
                    name          = extra_name.strip(),
                    breed         = extra_breeds[i]  if i < len(extra_breeds)  else '',
                    age           = int(extra_ages[i])    if i < len(extra_ages)    and extra_ages[i].strip()    else None,
                    weight        = float(extra_weights[i]) if i < len(extra_weights) and extra_weights[i].strip() else None,
                    gender        = extra_genders[i] if i < len(extra_genders) else None,
                    spayed_neutered = (extra_spayed[i] == 'yes') if i < len(extra_spayed) else False,
                    vet_name      = request.form.get('vet_name'),
                    vet_phone     = request.form.get('vet_phone'),
                )
                db.session.add(extra_pet)

            current_user.onboarding_complete = True
            if request.form.get('waiver_accepted') == '1':
                from datetime import datetime as _dt
                current_user.waiver_accepted    = True
                current_user.waiver_accepted_at = _dt.now()
            db.session.commit()

            flash(f'Welcome to Ruff Life Retreat! {pet.name} has been added to your account. Please bring vaccination records (Bordetella, Rabies, DHPP) to your first visit.', 'success')
            return redirect(url_for('customer.dashboard'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error during onboarding: {str(e)}', 'danger')
            return render_template('customer/onboarding.html')
    
    return render_template('customer/onboarding.html')

@bp.route('/dashboard')
@login_required
def dashboard():
    if not current_user.onboarding_complete:
        return redirect(url_for('customer.onboarding'))

    from app.models import Appointment, DaycareEnrollment, DaycareAttendance, ReportCard, ServiceBlock, Boarding, CustomerPhoto
    from datetime import date, timedelta
    import json

    today = date.today()

    pets = Pet.query.filter_by(user_id=current_user.id, is_active=True).all()

    # Upcoming appointments — show all pending and confirmed
    # For boarding: hide if an active or completed Boarding record already exists
    # (approved boardings show in the Boarding tab instead)
    handled_boarding_pet_dates = {
        (b.pet_id, b.check_in_date) for b in Boarding.query
        .join(Pet, Boarding.pet_id == Pet.id)
        .filter(Pet.user_id == current_user.id,
                Boarding.status.in_(['active', 'completed']))
        .all()
    }
    all_upcoming = (Appointment.query
        .filter_by(user_id=current_user.id)
        .filter(Appointment.appointment_date >= today)
        .filter(Appointment.status.in_(['pending', 'confirmed']))
        .order_by(Appointment.appointment_date.asc())
        .all())
    upcoming_appointments = [
        a for a in all_upcoming
        if not (a.service_type and 'boarding' in a.service_type.name.lower()
                and (a.pet_id, a.appointment_date) in handled_boarding_pet_dates)
    ]

    # Cancelled future reservations not yet acknowledged by the customer
    cancelled_upcoming = (Appointment.query
        .filter_by(user_id=current_user.id)
        .filter(Appointment.appointment_date >= today)
        .filter(Appointment.status == 'cancelled')
        .filter(Appointment.cancel_acknowledged == False)
        .order_by(Appointment.appointment_date.asc())
        .all())

    past_appointments = (Appointment.query
        .filter_by(user_id=current_user.id)
        .filter(db.or_(
            Appointment.appointment_date < today,
            Appointment.status == 'completed',
            db.and_(
                Appointment.status == 'cancelled',
                db.or_(
                    Appointment.appointment_date < today,
                    Appointment.cancel_acknowledged == True
                )
            )
        ))
        .order_by(Appointment.appointment_date.desc())
        .limit(10).all())

    upcoming_boarding = (Boarding.query
        .join(Pet, Boarding.pet_id == Pet.id)
        .filter(Pet.user_id == current_user.id, Boarding.status == 'active',
                Boarding.check_out_date >= today)
        .order_by(Boarding.check_in_date.asc()).all())

    # Map boarding.id → linked appointment.id so customers can edit from the dashboard
    boarding_appt_map = {}
    for b in upcoming_boarding:
        linked = (Appointment.query
            .filter_by(pet_id=b.pet_id, status='confirmed')
            .filter(Appointment.appointment_date == b.check_in_date)
            .first())
        if linked:
            boarding_appt_map[b.id] = linked.id

    past_boarding = (Boarding.query
        .join(Pet, Boarding.pet_id == Pet.id)
        .filter(Pet.user_id == current_user.id, Boarding.status == 'completed')
        .order_by(Boarding.check_out_date.desc()).limit(10).all())

    enrollments = (DaycareEnrollment.query
        .join(Pet, DaycareEnrollment.pet_id == Pet.id)
        .filter(Pet.user_id == current_user.id, DaycareEnrollment.active == True)
        .all())

    pet_ids = [p.id for p in pets]
    report_cards = (ReportCard.query
        .filter(ReportCard.pet_id.in_(pet_ids))
        .filter(ReportCard.sent_at.isnot(None))
        .order_by(ReportCard.card_date.desc())
        .limit(20).all())

    blocks = (ServiceBlock.query
        .filter(ServiceBlock.end_date >= today,
                ServiceBlock.start_date <= today + timedelta(days=90))
        .order_by(ServiceBlock.start_date.asc()).all())

    import calendar as cal_mod
    cal_mod.setfirstweekday(6)  # 6 = Sunday, matches Su/Mo/Tu/We/Th/Fr/Sa headers
    months = []
    for offset in range(3):
        m = (today.month - 1 + offset) % 12 + 1
        y = today.year + ((today.month - 1 + offset) // 12)
        months.append({'year': y, 'month': m,
                       'name': cal_mod.month_name[m],
                       'weeks': cal_mod.monthcalendar(y, m)})

    blocked_dates = set()
    for b in blocks:
        d = b.start_date
        while d <= b.end_date:
            blocked_dates.add(d.isoformat())
            d += timedelta(days=1)

    customer_photos = (CustomerPhoto.query
        .filter_by(user_id=current_user.id)
        .order_by(CustomerPhoto.uploaded_at.desc())
        .all())

    # ── Boarding cost estimates for upcoming stays ───────────────────────────
    try:
        from app.routes.admin import _boarding_days as _bd, _parse_addons_from_notes as _pan
        from app.rate_resolver import get_pet_boarding_rate as _gpbr, get_rates as _gr
        _rates = _gr(current_user)

        # Group by stay dates so siblings share the same primary/additional logic
        _stay_map = {}
        for b in upcoming_boarding:
            _stay_map.setdefault((b.check_in_date, b.check_out_date), []).append(b)

        boarding_estimates = {}
        for (cin, cout_d), stay_bs in _stay_map.items():
            stay_bs_sorted = sorted(stay_bs, key=lambda x: x.pet_id)
            for i, b in enumerate(stay_bs_sorted):
                is_add = (i > 0)
                days   = _bd(b)
                rate   = _gpbr(b.pet, current_user, is_additional=is_add)
                base   = rate * days
                addons, _ = _pan(b.special_notes or '', structured_only=True)
                addon_total = 0.0
                for a in addons:
                    n = a.lower()
                    if 'spa bath' in n and 'nail' in n:
                        addon_total += float(_rates.get('addon_spa_bath_nails', 0) or 0)
                    elif 'spa bath' in n or 'bath' in n:
                        addon_total += float(_rates.get('addon_spa_bath', 0) or 0)
                    elif 'nail' in n:
                        addon_total += float(_rates.get('addon_nail_trim', 0) or 0)
                boarding_estimates[b.id] = {
                    'days': days, 'nightly': rate, 'base': base,
                    'addon_total': addon_total, 'total': base + addon_total,
                    'is_additional': is_add,
                }
    except Exception:
        boarding_estimates = {}

    from datetime import timedelta as _td
    return render_template('customer/dashboard.html',
                           timedelta=_td,
                           pets=pets,
                           upcoming_appointments=upcoming_appointments,
                           cancelled_upcoming=cancelled_upcoming,
                           past_appointments=past_appointments,
                           upcoming_boarding=upcoming_boarding,
                           boarding_appt_map=boarding_appt_map,
                           boarding_estimates=boarding_estimates,
                           past_boarding=past_boarding,
                           enrollments=enrollments,
                           report_cards=report_cards,
                           blocks=blocks,
                           months=months,
                           blocked_dates=json.dumps(list(blocked_dates)),
                           customer_photos=customer_photos,
                           today=today)


@bp.route('/boarding-estimate')
@login_required
def boarding_estimate_calc():
    """AJAX: return a boarding cost estimate for given dates and pets."""
    from datetime import date as _date
    from flask import jsonify
    from app.rate_resolver import get_pet_boarding_rate as _gpbr, get_rates as _gr

    try:
        check_in  = _date.fromisoformat(request.args.get('check_in', ''))
        check_out = _date.fromisoformat(request.args.get('check_out', ''))
    except (ValueError, TypeError):
        return jsonify({'error': 'Invalid dates'}), 400

    if check_out <= check_in:
        return jsonify({'error': 'Check-out must be after check-in'}), 400

    # Selected pet IDs — default to all active pets
    raw_ids = request.args.getlist('pet_ids')
    selected_ids = set()
    for r in raw_ids:
        try:
            selected_ids.add(int(r))
        except (ValueError, TypeError):
            pass

    all_pets = Pet.query.filter_by(user_id=current_user.id, is_active=True)\
                        .order_by(Pet.id).all()
    chosen_pets = [p for p in all_pets if not selected_ids or p.id in selected_ids]

    if not chosen_pets:
        return jsonify({'error': 'No pets selected'}), 400

    # Nights: base nights + 1 for 5 PM pickup (conservative estimate)
    base_days = max((check_out - check_in).days, 1)
    nights    = base_days + 1   # assume standard 5 PM pickup

    _rates = _gr(current_user)
    lines  = []
    total  = 0.0

    for i, pet in enumerate(chosen_pets):
        is_add = (i > 0)
        rate   = _gpbr(pet, current_user, is_additional=is_add)
        amt    = rate * nights
        parts  = [f'{nights} night{"s" if nights != 1 else ""} @ ${rate:.0f}/night']
        if is_add:
            parts.append('additional pet rate')
        lines.append({'pet': pet.name, 'detail': ' · '.join(parts), 'amount': round(amt, 2)})
        total += amt

    return jsonify({
        'ok':     True,
        'lines':  lines,
        'total':  round(total, 2),
        'nights': nights,
        'note':   ('Estimate based on standard 5 PM pickup. '
                   'Final invoice may differ with early pickup, add-ons, or custom adjustments.'),
    })


@bp.route('/my-photos')
@login_required
def my_photos():
    """Customer-facing read-only photo gallery."""
    from app.models import CustomerPhoto
    photos = (CustomerPhoto.query
              .filter_by(user_id=current_user.id)
              .order_by(CustomerPhoto.uploaded_at.desc())
              .all())
    return render_template('customer/my_photos.html', photos=photos)


@bp.route('/profile/update', methods=['POST'])
@login_required
def update_profile():
    """Customer updates their own basic info."""
    current_user.first_name = request.form.get('first_name', '').strip() or current_user.first_name
    current_user.last_name  = request.form.get('last_name', '').strip() or current_user.last_name
    current_user.phone      = request.form.get('phone', '').strip() or None
    current_user.address    = request.form.get('address', '').strip() or None
    current_user.city       = request.form.get('city', '').strip() or None
    current_user.state      = request.form.get('state', '').strip() or None
    current_user.zip_code   = request.form.get('zip_code', '').strip() or None
    current_user.sms_opt_in = request.form.get('sms_opt_in') == '1'
    db.session.commit()
    flash('Profile updated successfully.', 'success')
    return redirect(url_for('customer.dashboard') + '#profile')

@bp.route('/pets')
@login_required
def pets():
    if not current_user.onboarding_complete:
        return redirect(url_for('customer.onboarding'))
    pets = Pet.query.filter_by(user_id=current_user.id).all()
    return render_template('customer/pets.html', pets=pets)

@bp.route('/pets/add', methods=['GET', 'POST'])
@login_required
def add_pet():
    if not current_user.onboarding_complete:
        return redirect(url_for('customer.onboarding'))
        
    if request.method == 'POST':
        try:
            pet = Pet(
                user_id=current_user.id,
                name=request.form.get('name'),
                breed=request.form.get('breed'),
                age=request.form.get('age'),
                weight=request.form.get('weight'),
                gender=request.form.get('gender'),
                spayed_neutered=request.form.get('spayed_neutered') == 'yes',
                microchipped=request.form.get('microchipped') == 'yes',
                microchip_number=request.form.get('microchip_number'),
                vet_name=request.form.get('vet_name'),
                vet_phone=request.form.get('vet_phone'),
                medical_notes=request.form.get('medical_notes')
            )
            
            if 'photo' in request.files:
                file = request.files['photo']
                if file and file.filename and allowed_file(file.filename):
                    filename = secure_filename(f"pet_{current_user.id}_{pet.name}_{file.filename}")
                    filepath = os.path.join('app/static/uploads', filename)
                    file.save(filepath)
                    pet.photo_path = filename
            
            if 'vaccination_record' in request.files:
                file = request.files['vaccination_record']
                if file and file.filename and allowed_file(file.filename):
                    filename = secure_filename(f"vaccine_{current_user.id}_{pet.name}_{file.filename}")
                    filepath = os.path.join('app/static/uploads', filename)
                    file.save(filepath)
                    pet.vaccination_record_path = filename
            
            db.session.add(pet)
            db.session.flush()  # Flush to get pet.id without committing
            
            # ========== NEW: Handle vaccination records ==========
            vaccine_names = request.form.getlist('vaccine_name[]')
            vaccine_dates = request.form.getlist('vaccination_date[]')
            vaccine_expirations = request.form.getlist('expiration_date[]')
            vaccine_vets = request.form.getlist('veterinarian[]')
            vaccine_clinics = request.form.getlist('clinic_name[]')
            vaccine_lots = request.form.getlist('lot_number[]')
            vaccine_notes = request.form.getlist('vaccine_notes[]')
            
            # Create VaccinationRecord entries
            for i in range(len(vaccine_names)):
                if vaccine_names[i] and vaccine_dates[i] and vaccine_expirations[i]:
                    # Handle "Other" vaccine name
                    vaccine_name = vaccine_names[i]
                    if vaccine_name == 'Other' and i < len(request.form.getlist('other_vaccine_name[]')):
                        other_names = request.form.getlist('other_vaccine_name[]')
                        if i < len(other_names) and other_names[i]:
                            vaccine_name = other_names[i]
                    
                    vaccination = VaccinationRecord(
                        pet_id=pet.id,
                        vaccine_name=vaccine_name,
                        vaccination_date=datetime.strptime(vaccine_dates[i], '%Y-%m-%d').date(),
                        expiration_date=datetime.strptime(vaccine_expirations[i], '%Y-%m-%d').date(),
                        veterinarian=vaccine_vets[i] if i < len(vaccine_vets) else None,
                        clinic_name=vaccine_clinics[i] if i < len(vaccine_clinics) else None,
                        lot_number=vaccine_lots[i] if i < len(vaccine_lots) else None,
                        notes=vaccine_notes[i] if i < len(vaccine_notes) else None
                    )
                    db.session.add(vaccination)
            # ========== END NEW CODE ==========

            db.session.commit()

            # Audit: document upload
            if pet.vaccination_record_path:
                audit('vaccination.document_uploaded', 'pet', pet.id, pet.name,
                      f'{current_user.first_name} {current_user.last_name} uploaded a vaccination document for {pet.name} during pet registration')
            # Audit: individual records entered
            added_vaccines = [vaccine_names[i] for i in range(len(vaccine_names)) if vaccine_names[i] and i < len(vaccine_dates) and vaccine_dates[i]]
            if added_vaccines:
                audit('vaccination.records_added', 'pet', pet.id, pet.name,
                      f'{current_user.first_name} {current_user.last_name} submitted {len(added_vaccines)} vaccination record(s) for {pet.name}: {", ".join(added_vaccines)}')

            flash(f'{pet.name} has been added successfully with vaccination records!', 'success')
            return redirect(url_for('customer.pets'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error adding pet: {str(e)}', 'danger')
            
    return render_template('customer/add_pet.html')

@bp.route('/pets/<int:pet_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_pet(pet_id):
    if not current_user.onboarding_complete:
        return redirect(url_for('customer.onboarding'))
    
    pet = Pet.query.get_or_404(pet_id)
    
    # Make sure the pet belongs to the current user
    if pet.user_id != current_user.id:
        flash('You can only edit your own pets.', 'danger')
        return redirect(url_for('customer.pets'))
    
    if request.method == 'POST':
        try:
            # Update basic info
            pet.name = request.form.get('name')
            pet.breed = request.form.get('breed')
            pet.age = request.form.get('age')
            pet.weight = request.form.get('weight')
            pet.gender = request.form.get('gender')
            pet.spayed_neutered = request.form.get('spayed_neutered') == 'yes'
            pet.microchipped = request.form.get('microchipped') == 'yes'
            pet.microchip_number = request.form.get('microchip_number')
            pet.vet_name = request.form.get('vet_name')
            pet.vet_phone = request.form.get('vet_phone')
            pet.medical_notes = request.form.get('medical_notes')
            
            # Handle photo upload
            if 'photo' in request.files:
                file = request.files['photo']
                if file and file.filename and allowed_file(file.filename):
                    # Delete old photo if exists
                    if pet.photo_path:
                        old_photo = os.path.join('app/static/uploads', pet.photo_path)
                        if os.path.exists(old_photo):
                            try:
                                os.remove(old_photo)
                            except:
                                pass
                    
                    # Save new photo
                    filename = secure_filename(f"pet_{current_user.id}_{pet.name}_{file.filename}")
                    filepath = os.path.join('app/static/uploads', filename)
                    file.save(filepath)
                    pet.photo_path = filename
            
            # Handle vaccine record upload
            if 'vaccination_record' in request.files:
                file = request.files['vaccination_record']
                if file and file.filename and allowed_file(file.filename):
                    # Delete old record if exists
                    if pet.vaccination_record_path:
                        old_record = os.path.join('app/static/uploads', pet.vaccination_record_path)
                        if os.path.exists(old_record):
                            try:
                                os.remove(old_record)
                            except:
                                pass
                    
                    # Save new record
                    filename = secure_filename(f"vaccine_{current_user.id}_{pet.name}_{file.filename}")
                    filepath = os.path.join('app/static/uploads', filename)
                    file.save(filepath)
                    pet.vaccination_record_path = filename
            
            # ========== NEW: Handle vaccination records (for edit) ==========
            vaccine_names = request.form.getlist('vaccine_name[]')
            vaccine_dates = request.form.getlist('vaccination_date[]')
            vaccine_expirations = request.form.getlist('expiration_date[]')
            vaccine_vets = request.form.getlist('veterinarian[]')
            vaccine_clinics = request.form.getlist('clinic_name[]')
            vaccine_lots = request.form.getlist('lot_number[]')
            vaccine_notes = request.form.getlist('vaccine_notes[]')
            
            # Only add new vaccination records if data is provided
            for i in range(len(vaccine_names)):
                if vaccine_names[i] and vaccine_dates[i] and vaccine_expirations[i]:
                    # Handle "Other" vaccine name
                    vaccine_name = vaccine_names[i]
                    if vaccine_name == 'Other' and i < len(request.form.getlist('other_vaccine_name[]')):
                        other_names = request.form.getlist('other_vaccine_name[]')
                        if i < len(other_names) and other_names[i]:
                            vaccine_name = other_names[i]
                    
                    vaccination = VaccinationRecord(
                        pet_id=pet.id,
                        vaccine_name=vaccine_name,
                        vaccination_date=datetime.strptime(vaccine_dates[i], '%Y-%m-%d').date(),
                        expiration_date=datetime.strptime(vaccine_expirations[i], '%Y-%m-%d').date(),
                        veterinarian=vaccine_vets[i] if i < len(vaccine_vets) else None,
                        clinic_name=vaccine_clinics[i] if i < len(vaccine_clinics) else None,
                        lot_number=vaccine_lots[i] if i < len(vaccine_lots) else None,
                        notes=vaccine_notes[i] if i < len(vaccine_notes) else None
                    )
                    db.session.add(vaccination)
            # ========== END NEW CODE ==========

            db.session.commit()

            # Audit: document upload
            if 'vaccination_record' in request.files and request.files['vaccination_record'].filename:
                audit('vaccination.document_uploaded', 'pet', pet.id, pet.name,
                      f'{current_user.first_name} {current_user.last_name} uploaded a vaccination document for {pet.name}')
            # Audit: individual records entered
            added_vaccines = [vaccine_names[i] for i in range(len(vaccine_names)) if vaccine_names[i] and i < len(vaccine_dates) and vaccine_dates[i]]
            if added_vaccines:
                audit('vaccination.records_added', 'pet', pet.id, pet.name,
                      f'{current_user.first_name} {current_user.last_name} submitted {len(added_vaccines)} vaccination record(s) for {pet.name}: {", ".join(added_vaccines)}')

            flash(f'{pet.name} has been updated successfully!', 'success')
            return redirect(url_for('customer.pets'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error updating pet: {str(e)}', 'danger')
    
    from datetime import date
    return render_template('customer/edit_pet.html', pet=pet, today=date.today())

@bp.route('/book', methods=['GET', 'POST'])
@login_required
def book_appointment():
    if not current_user.onboarding_complete:
        return redirect(url_for('customer.onboarding'))

    from app.settings_service import get_setting as _gs, sms_enabled as _noop
    from flask import current_app as _app

    def _toggle(key, default='1'):
        v = _gs(key)
        return (v if v is not None else default) in ('1', 'true', 'on', 'yes')

    # Portal-level booking gate
    portal_open = _toggle('portal_booking_enabled')
    if not portal_open:
        closed_msg = _gs('portal_booking_closed_msg') or 'Online booking is temporarily unavailable. Please call us to reserve.'
        flash(closed_msg, 'warning')
        return redirect(url_for('customer.dashboard'))

    # Service-specific enable/disable
    boarding_enabled = _toggle('service_boarding_enabled')
    daycare_enabled  = _toggle('service_daycare_enabled')

    # Add-on visibility
    addon_spa_bath_nails = _toggle('portal_addon_spa_bath_nails')
    addon_spa_bath       = _toggle('portal_addon_spa_bath')
    addon_nail_trim      = _toggle('portal_addon_nail_trim')

    def _get_addon_rates():
        try:
            sbn = float(_gs('addon_spa_bath_nails') or 20.0)
        except (ValueError, TypeError):
            sbn = 20.0
        try:
            sb = float(_gs('addon_spa_bath') or 15.0)
        except (ValueError, TypeError):
            sb = 15.0
        try:
            nt = float(_gs('addon_nail_trim') or 10.0)
        except (ValueError, TypeError):
            nt = 10.0
        return {'addon_spa_bath_nails': sbn, 'addon_spa_bath': sb, 'addon_nail_trim': nt}

    # Advance booking window
    try:
        booking_min = int(_gs('booking_min_advance_days') or 1)
    except (ValueError, TypeError):
        booking_min = 1
    try:
        booking_max = int(_gs('booking_max_advance_days') or 365)
    except (ValueError, TypeError):
        booking_max = 365

    pets = Pet.query.filter_by(user_id=current_user.id).all()
    services = ServiceType.query.filter(
        ServiceType.name.ilike('%boarding%')
    ).all()

    # Build set of blocked dates — boarding service blocks + blackout dates
    from app.models import ServiceBlock, ServiceType as _ST, BlackoutDate
    from datetime import timedelta
    import json as _json
    today = datetime.now().date()

    _boarding_svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
    future_blocks = (ServiceBlock.query
        .filter(ServiceBlock.end_date >= today)
        .filter(ServiceBlock.service_type_id == _boarding_svc.id if _boarding_svc else False)
        .order_by(ServiceBlock.start_date.asc()).all()) if _boarding_svc else []

    # Build a flat set of all individually blocked date strings for the JS date picker
    blocked_dates = set()
    for b in future_blocks:
        d = b.start_date
        while d <= b.end_date:
            blocked_dates.add(d.isoformat())
            d += timedelta(days=1)

    # Blackout dates — warn only (don't hard-block), pass as JSON for JS warning
    blackout_ranges = []
    for bo in BlackoutDate.query.filter(BlackoutDate.end_date >= today).all():
        blackout_ranges.append({
            'start': bo.start_date.isoformat(),
            'end':   bo.end_date.isoformat(),
            'reason': bo.reason or 'Facility closed',
        })

    blocked_dates_json   = _json.dumps(sorted(blocked_dates))
    blackout_ranges_json = _json.dumps(blackout_ranges)

    # Add-on blackout ranges — suppress add-ons when checkout date falls within these
    from app.models import AddonBlackout as _AddonBlackout
    addon_blackout_ranges = [
        {'start': b.start_date.isoformat(), 'end': b.end_date.isoformat(), 'label': b.label or ''}
        for b in _AddonBlackout.query.filter(_AddonBlackout.end_date >= today).all()
    ]
    addon_blackout_ranges_json = _json.dumps(addon_blackout_ranges)

    if request.method == 'POST':
        try:
            service_choice = request.form.get('service_choice', 'boarding')
            pet_ids        = request.form.getlist('pet_ids')

            # Service-level toggle enforcement
            if service_choice == 'boarding' and not boarding_enabled:
                flash('Boarding is not currently available for online booking. Please call us.', 'warning')
                return redirect(url_for('customer.book_appointment'))
            if service_choice == 'daycare' and not daycare_enabled:
                flash('Daycare waitlist is not currently open for online requests. Please call us.', 'warning')
                return redirect(url_for('customer.book_appointment'))

            if not pet_ids:
                flash('Please select at least one pet.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            # ── DAYCARE VISIT REQUEST PATH ───────────────────────────────────
            if service_choice == 'daycare':
                from app.models import DaycareEnrollment, DaycareWaitlist, ServiceType as _ST2
                daycare_type = request.form.get('daycare_type', 'single')

                selected_ids  = [int(pid) for pid in pet_ids]
                selected_pets = Pet.query.filter(
                    Pet.id.in_(selected_ids), Pet.user_id == current_user.id
                ).all()
                if len(selected_pets) != len(set(selected_ids)):
                    flash('One or more selected pets could not be found on your account.', 'danger')
                    return redirect(url_for('customer.book_appointment'))

                # ── Multi-day: add to recurring waitlist ─────────────────────
                if daycare_type == 'multi':
                    dc_days = request.form.getlist('dc_days')
                    valid_days = {'monday','tuesday','wednesday','thursday','friday','saturday'}
                    chosen = [d for d in dc_days if d in valid_days]
                    if not chosen:
                        flash('Please select at least one preferred day.', 'danger')
                        return redirect(url_for('customer.book_appointment'))

                    added = []
                    for pet in selected_pets:
                        entry = DaycareWaitlist(
                            first_name = current_user.first_name,
                            last_name  = current_user.last_name,
                            email      = current_user.email,
                            phone      = current_user.phone or '',
                            pet_name   = pet.name,
                            breed      = pet.breed or '',
                            user_id    = current_user.id,
                            monday     = 'monday'    in chosen,
                            tuesday    = 'tuesday'   in chosen,
                            wednesday  = 'wednesday' in chosen,
                            thursday   = 'thursday'  in chosen,
                            friday     = 'friday'    in chosen,
                            saturday   = 'saturday'  in chosen,
                        )
                        db.session.add(entry)
                        added.append(pet.name)

                    db.session.commit()
                    if added:
                        day_labels = [d.capitalize() for d in ['monday','tuesday','wednesday','thursday','friday','saturday'] if d in chosen]
                        names = ', '.join(added)
                        flash(
                            f'{names} has been added to our recurring daycare waitlist for '
                            f'{", ".join(day_labels)}. We\'ll reach out once a spot opens!',
                            'success'
                        )
                    return redirect(url_for('customer.dashboard'))

                # ── Single-day: visit request ────────────────────────────────
                daycare_date_str = request.form.get('daycare_date', '').strip()
                if not daycare_date_str:
                    flash('Please select a visit date.', 'danger')
                    return redirect(url_for('customer.book_appointment'))

                try:
                    daycare_date = datetime.strptime(daycare_date_str, '%Y-%m-%d').date()
                except ValueError:
                    flash('Invalid date selected.', 'danger')
                    return redirect(url_for('customer.book_appointment'))

                daycare_svc = _ST2.query.filter(_ST2.name.ilike('%daycare%')).first()
                if not daycare_svc:
                    flash('Daycare service is not configured. Please contact us directly.', 'danger')
                    return redirect(url_for('customer.book_appointment'))

                added = []
                for pet in selected_pets:
                    # Already a regular enrolled pet?
                    if DaycareEnrollment.query.filter_by(pet_id=pet.id, active=True, is_walkin=False).first():
                        flash(f'{pet.name} is already enrolled in daycare — no need to request a visit separately.', 'info')
                        continue
                    # Duplicate request for same pet + date?
                    dup = Appointment.query.filter_by(
                        pet_id=pet.id,
                        service_type_id=daycare_svc.id,
                        appointment_date=daycare_date,
                    ).filter(Appointment.status.in_(['pending', 'confirmed'])).first()
                    if dup:
                        flash(f'A daycare visit for {pet.name} on {daycare_date.strftime("%b %d")} is already pending or confirmed.', 'info')
                        continue

                    appt = Appointment(
                        user_id         = current_user.id,
                        pet_id          = pet.id,
                        service_type_id = daycare_svc.id,
                        appointment_date= daycare_date,
                        status          = 'pending',
                        notes           = 'Single-day daycare visit request',
                    )
                    db.session.add(appt)
                    added.append(pet.name)

                db.session.commit()
                if added:
                    names = ', '.join(added)
                    flash(
                        f'Visit request for {names} on {daycare_date.strftime("%A, %B %d")} has been submitted! '
                        f'You\'ll receive a confirmation once staff approves it.',
                        'success'
                    )
                return redirect(url_for('customer.dashboard'))

            # ── BOARDING PATH ────────────────────────────────────────────────
            date_str          = request.form.get('appointment_date')
            time_str          = request.form.get('appointment_time', '08:00')
            checkout_date_str = request.form.get('checkout_date', '').strip()
            service_type_id   = request.form.get('service_type_id')

            if not date_str:
                flash('Please select a check-in date.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            appointment_date = datetime.strptime(date_str, '%Y-%m-%d').date()

            # Advance booking window enforcement
            days_out = (appointment_date - today).days
            if days_out < booking_min:
                flash(f'Bookings require at least {booking_min} day{"s" if booking_min != 1 else ""} advance notice.', 'danger')
                return redirect(url_for('customer.book_appointment'))
            if days_out > booking_max:
                flash(f'Bookings can only be made up to {booking_max} days in advance.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            # Server-side block validation — can't be bypassed by disabling JS
            if date_str in blocked_dates:
                flash('The selected check-in date is unavailable due to a scheduled closure. Please choose a different date.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            if checkout_date_str and checkout_date_str in blocked_dates:
                flash('The selected check-out date is unavailable due to a scheduled closure. Please choose a different date.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            # Also check if the stay spans a blocked date
            if checkout_date_str:
                checkout_date = datetime.strptime(checkout_date_str, '%Y-%m-%d').date()
                d = appointment_date
                while d <= checkout_date:
                    if d.isoformat() in blocked_dates:
                        flash(f'Your requested stay includes {d.strftime("%B %d")}, which falls within a scheduled closure. Please adjust your dates.', 'danger')
                        return redirect(url_for('customer.book_appointment'))
                    d += timedelta(days=1)

            appointment_time = datetime.strptime(time_str, '%H:%M').time()
            start_datetime   = datetime.combine(appointment_date, appointment_time)

            # Vaccination check — only pets selected for THIS reservation
            from app.models import VaccinationRecord
            from datetime import date as date_type
            today_check = date_type.today()

            # Ownership-scoped lookup: only this customer's pets can match
            selected_ids  = [int(pid) for pid in pet_ids]
            selected_pets = Pet.query.filter(
                Pet.id.in_(selected_ids),
                Pet.user_id == current_user.id
            ).all()

            if len(selected_pets) != len(set(selected_ids)):
                flash('One or more selected pets could not be found on your account.', 'danger')
                return redirect(url_for('customer.book_appointment'))

            # For boarding — store check-out date+time in end_time
            end_datetime = None
            if checkout_date_str:
                try:
                    checkout_date = datetime.strptime(checkout_date_str, '%Y-%m-%d').date()
                    pickup_time_str = request.form.get('pickup_time', '17:00')
                    try:
                        pickup_time = datetime.strptime(pickup_time_str, '%H:%M').time()
                    except ValueError:
                        pickup_time = datetime.strptime('17:00', '%H:%M').time()
                    end_datetime = datetime.combine(checkout_date, pickup_time)
                except ValueError:
                    pass

            # Create one appointment per selected pet
            addon_map = {'spa_bath_nails': 'Spa Bath + Nail Trim ($30)', 'spa_bath': 'Spa Bath ($20)', 'nail_trim': 'Nail Trim ($15)'}
            selected_addons = [addon_map[a] for a in request.form.getlist('addons') if a in addon_map]
            addon_note  = ('\nAdd-ons: ' + ', '.join(selected_addons)) if selected_addons else ''
            base_notes  = request.form.get('notes', '').strip()
            full_notes  = (base_notes + addon_note).strip() or None

            created_appts = []
            for pet_id in pet_ids:
                appointment = Appointment(
                    user_id          = current_user.id,
                    pet_id           = pet_id,
                    service_type_id  = service_type_id,
                    appointment_date = appointment_date,
                    start_time       = start_datetime,
                    end_time         = end_datetime,
                    notes            = full_notes
                )
                db.session.add(appointment)
                created_appts.append((pet_id, appointment))

            db.session.commit()

            # Audit log — one entry per pet
            try:
                for _pid, _appt in created_appts:
                    _pet = Pet.query.get(_pid)
                    _pet_name = _pet.name if _pet else f'Pet #{_pid}'
                    _cout_str = f' → {checkout_date_str}' if checkout_date_str else ''
                    _addon_str = f' | Add-ons: {", ".join(selected_addons)}' if selected_addons else ''
                    audit(
                        'boarding.requested',
                        'appointment',
                        _appt.id,
                        f'{_pet_name} — {date_str}{_cout_str}',
                        f'{current_user.first_name} {current_user.last_name} submitted a boarding request for {_pet_name} '
                        f'({date_str}{_cout_str}){_addon_str}',
                    )
            except Exception:
                pass

            pet_names = [Pet.query.get(pid).name for pid in pet_ids if Pet.query.get(pid)]
            if len(pet_names) > 1:
                msg = f'Boarding request submitted for {", ".join(pet_names)}! We will confirm shortly.'
            else:
                msg = 'Boarding request submitted! We will confirm shortly.'
            flash(msg, 'success')
            return redirect(url_for('customer.dashboard'))
        except ValueError as e:
            flash(f'Invalid date or time format: {str(e)}', 'danger')
        except Exception as e:
            flash(f'Error booking appointment: {str(e)}', 'danger')
            db.session.rollback()
    
    from app.models import DaycareEnrollment as _DE
    enrolled_pet_ids = {
        e.pet_id for e in _DE.query.filter_by(active=True).all()
    }

    # Daycare capacity per day for the customer calendar widget
    _dc_days = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    daycare_capacity = {}
    for _dc_day in _dc_days:
        daycare_capacity[_dc_day] = _DE.query.filter_by(active=True).filter(
            getattr(_DE, _dc_day) == True
        ).count()
    daycare_capacity_json = _json.dumps(daycare_capacity)

    return render_template('customer/book_appointment.html',
                           pets=pets,
                           services=services,
                           blocked_dates_json=blocked_dates_json,
                           blackout_ranges_json=blackout_ranges_json,
                           future_blocks=future_blocks,
                           today=today,
                           daycare_min_date=(today + timedelta(days=1)).isoformat(),
                           enrolled_pet_ids=enrolled_pet_ids,
                           daycare_capacity_json=daycare_capacity_json,
                           boarding_enabled=boarding_enabled,
                           daycare_enabled=daycare_enabled,
                           booking_min=booking_min,
                           booking_max=booking_max,
                           addon_spa_bath_nails=addon_spa_bath_nails,
                           addon_spa_bath=addon_spa_bath,
                           addon_nail_trim=addon_nail_trim,
                           addon_blackout_ranges_json=addon_blackout_ranges_json,
                           addon_rates=_get_addon_rates())

@bp.route('/available-times')
@login_required
def available_times():
    """
    Returns available 15-minute time slots for a given date and slot type.
    Slots already taken by active boarding reservations are excluded.
    """
    from app.models import Boarding
    from datetime import date as date_type
    import json

    date_str  = request.args.get('date', '')
    slot_type = request.args.get('type', 'checkin')  # 'checkin' or 'checkout'

    try:
        target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return json.dumps([]), 200, {'Content-Type': 'application/json'}

    # Generate slots from boarding hours settings (per-day drop-off / pick-up windows)
    weekday = target_date.weekday()  # 0=Mon … 6=Sun
    _DAY_NAMES = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    day_name = _DAY_NAMES[weekday]
    setting_key = 'boarding_dropoff_hours' if slot_type == 'checkin' else 'boarding_pickup_hours'

    open_str  = None
    close_str = None
    day_closed = False

    # 1. Check for a date-specific override first
    try:
        from app.models import BoardingHoursOverride
        ov = BoardingHoursOverride.query.filter_by(override_date=target_date).first()
        if ov:
            if slot_type == 'checkin':
                day_closed = ov.dropoff_closed
                open_str   = ov.dropoff_open
                close_str  = ov.dropoff_close
            else:
                day_closed = ov.pickup_closed
                open_str   = ov.pickup_open
                close_str  = ov.pickup_close
    except Exception:
        pass

    # 2. Fall back to weekly settings when no override was found
    if not day_closed and not open_str:
        try:
            from app.settings_service import get_setting as _gs2
            import json as _json2
            raw = _gs2(setting_key)
            if raw and raw != '{}':
                hours_cfg = _json2.loads(raw)
                day_cfg   = hours_cfg.get(day_name, {})
                day_closed = day_cfg.get('closed', False)
                if not day_closed:
                    open_str  = day_cfg.get('open')
                    close_str = day_cfg.get('close')
        except Exception:
            pass

    # Fallback to legacy hardcoded schedule if settings not configured
    if not day_closed and (not open_str or not close_str):
        if weekday == 6:    # Sunday
            open_str, close_str = '15:00', '18:00'
        elif weekday == 5:  # Saturday
            open_str, close_str = ('07:00', '11:00') if slot_type == 'checkin' else ('17:00', '18:00')
        else:               # Mon-Fri
            open_str, close_str = '07:00', '18:00'

    # Build 15-minute increments between open and close
    slots = []
    if not day_closed and open_str and close_str:
        def _t2m(t):
            h, m = map(int, t.split(':'))
            return h * 60 + m
        cur = _t2m(open_str)
        end = _t2m(close_str)
        while cur < end:
            h, m = divmod(cur, 60)
            time_str = f'{h:02d}:{m:02d}'
            display  = datetime.strptime(time_str, '%H:%M').strftime('%I:%M %p').lstrip('0')
            slots.append({'time': time_str, 'display': display})
            cur += 15

    # Remove lunch break slots
    try:
        from app.settings_service import get_setting as _gs_lunch
        import json as _json_lunch
        lunch_raw = _gs_lunch('boarding_lunch_hours')
        if lunch_raw and lunch_raw != '{}':
            lunch_cfg = _json_lunch.loads(lunch_raw)
            lunch_day = lunch_cfg.get(day_name, {})
            if not lunch_day.get('closed', True):  # 'closed' here means "No Break"
                l_open  = lunch_day.get('open', '')
                l_close = lunch_day.get('close', '')
                if l_open and l_close:
                    slots = [s for s in slots if not (l_open <= s['time'] < l_close)]
    except Exception:
        pass

    # Find already-taken slots on this date.
    # A slot is unavailable if ANY boarding — drop-off OR pick-up — claims it,
    # since staff can only handle one arrival/departure at a time.
    # Same household (same user_id) may share a slot — they arrive/depart together.
    taken = set()

    # Check-ins on this date (all other households)
    for b in Boarding.query.filter(
        Boarding.check_in_date == target_date,
        Boarding.status.in_(['active', 'pending']),
        Boarding.user_id != current_user.id,
    ).all():
        if b.check_in_time:
            taken.add(str(b.check_in_time)[:5])

    # Check-outs on this date (all other households)
    for b in Boarding.query.filter(
        Boarding.check_out_date == target_date,
        Boarding.status.in_(['active', 'pending']),
        Boarding.user_id != current_user.id,
    ).all():
        if b.check_out_time:
            taken.add(str(b.check_out_time)[:5])

    # Return only available slots, marking taken ones so UI can show them
    result = [
        {'time': s['time'], 'display': s['display'], 'available': s['time'] not in taken}
        for s in slots
    ]

    return json.dumps(result), 200, {'Content-Type': 'application/json'}


@bp.route('/pets/<int:pet_id>/vaccinations/<int:record_id>/delete', methods=['POST'])
@login_required
def delete_vaccination_record(pet_id, record_id):
    """Customer removes an expired vaccination record. Staff are notified via SMS."""
    from app.models import VaccinationRecord, Pet
    from datetime import date as _date

    pet = Pet.query.get_or_404(pet_id)
    if pet.user_id != current_user.id:
        return {'ok': False, 'error': 'Forbidden'}, 403

    rec = VaccinationRecord.query.get_or_404(record_id)
    if rec.pet_id != pet_id:
        return {'ok': False, 'error': 'Not found'}, 404

    # Only allow deletion of expired records
    if not rec.is_expired:
        return {'ok': False, 'error': 'Only expired records can be removed.'}, 400

    vaccine_name   = rec.vaccine_name
    expiration_str = rec.expiration_date.strftime('%m/%d/%Y') if rec.expiration_date else 'unknown'

    db.session.delete(rec)
    db.session.commit()

    # Notify staff
    try:
        from app.sms_service import _send
        staff_phones = current_app.config.get('STAFF_ALERT_PHONES', [])
        owner = current_user
        body = (
            f"📋 Vaccination record removed by customer:\n"
            f"Pet: {pet.name}\n"
            f"Owner: {owner.first_name} {owner.last_name}\n"
            f"Vaccine: {vaccine_name} (expired {expiration_str})\n"
            f"Review: rufflife.app/admin/pet/{pet_id}"
        )
        for phone in staff_phones:
            _send(phone, body)
    except Exception:
        pass  # Don't fail the delete if SMS errors

    return {'ok': True}


@bp.route('/pets/<int:pet_id>/vaccinations/<int:record_id>/vet-appt', methods=['POST'])
@login_required
def save_vet_appt(pet_id, record_id):
    """Customer saves a scheduled vet appointment date for a vaccination record."""
    from app.models import VaccinationRecord, Pet
    from datetime import datetime as _dt

    pet = Pet.query.get_or_404(pet_id)
    if pet.user_id != current_user.id:
        return {'ok': False, 'error': 'Forbidden'}, 403

    rec = VaccinationRecord.query.get_or_404(record_id)
    if rec.pet_id != pet_id:
        return {'ok': False, 'error': 'Not found'}, 404

    data = request.get_json(silent=True) or {}
    appt_str = data.get('vet_appt_date', '').strip()
    note     = data.get('vet_appt_note', '').strip()

    if appt_str:
        try:
            rec.vet_appt_date = _dt.strptime(appt_str, '%Y-%m-%d').date()
        except ValueError:
            return {'ok': False, 'error': 'Invalid date format'}, 400
    else:
        rec.vet_appt_date = None  # allow clearing

    rec.vet_appt_note = note or None
    db.session.commit()

    return {'ok': True, 'vet_appt_date': appt_str, 'vet_appt_note': rec.vet_appt_note}


@bp.route('/pets/<int:pet_id>/vaccinations/ocr', methods=['POST'])
@login_required
def ocr_vaccination_record(pet_id):
    """
    Accept an uploaded vaccination record file, run OCR on it,
    and return extracted vaccine data as JSON for the form to pre-fill.
    """
    import json
    from app.vacc_ocr import extract_vaccination_data
    from werkzeug.utils import secure_filename
    import os, tempfile

    pet = Pet.query.get_or_404(pet_id)
    if pet.user_id != current_user.id and not current_user.is_admin:
        return json.dumps({'error': 'Unauthorized'}), 403

    file = request.files.get('file')
    if not file or not file.filename:
        return json.dumps({'error': 'No file provided'}), 400

    allowed = {'.pdf', '.jpg', '.jpeg', '.png', '.bmp', '.tiff'}
    ext = os.path.splitext(secure_filename(file.filename))[1].lower()
    if ext not in allowed:
        return json.dumps({'error': 'Unsupported file type'}), 400

    # Save to temp file for OCR processing
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        records = extract_vaccination_data(tmp_path)
        # Serialise dates to strings for JSON
        serialised = []
        for r in records:
            serialised.append({
                'vaccine_name':     r['vaccine_name'],
                'vaccination_date': r['vaccination_date'].strftime('%Y-%m-%d') if r['vaccination_date'] else '',
                'expiration_date':  r['expiration_date'].strftime('%Y-%m-%d')  if r['expiration_date']  else '',
                'confidence':       r['confidence'],
            })
        return json.dumps({'records': serialised}), 200, {'Content-Type': 'application/json'}
    except Exception as e:
        import traceback
        logger.error(f'OCR endpoint error: {e}\n{traceback.format_exc()}')
        return json.dumps({'error': str(e)}), 500
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


@bp.route('/chat', methods=['POST'])
@login_required
def customer_chat():
    """AI chat endpoint for customers — grounded in FAQ content."""
    import json
    from app.chat_service import chat_customer

    data    = request.get_json() or {}
    message = data.get('message', '').strip()
    history = data.get('history', [])

    if not message:
        return json.dumps({'error': 'No message provided'}), 400, {'Content-Type': 'application/json'}

    try:
        reply = chat_customer(message, history, user_id=current_user.id)
        return json.dumps({'reply': reply}), 200, {'Content-Type': 'application/json'}
    except Exception as e:
        import traceback
        logger.error(f'Customer chat error: {e}\n{traceback.format_exc()}')
        return json.dumps({'error': str(e)}), 500, {'Content-Type': 'application/json'}


@bp.route('/faq')
def faq():
    """Customer-facing FAQ page. No login required."""
    return render_template('customer/faq.html')

@bp.route('/appointment/<int:appt_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_appointment(appt_id):
    """Allow customer to edit a pending or confirmed boarding appointment.
    Drops back to pending for staff re-approval.
    Blocked within 24 hours of appointment date.
    """
    from app.models import Appointment, Pet, ServiceType, ServiceBlock, VaccinationRecord
    from datetime import timedelta, date as date_type
    import json as _json, re as _re

    appt = Appointment.query.filter_by(id=appt_id).first_or_404()

    # Ownership check
    if appt.user_id != current_user.id:
        flash('Access denied.', 'danger')
        return redirect(url_for('customer.dashboard'))

    # Only pending or confirmed
    if appt.status not in ('pending', 'confirmed'):
        flash('This appointment can no longer be edited.', 'warning')
        return redirect(url_for('customer.dashboard'))

    # 24-hour cutoff
    from datetime import datetime as _dt
    today = _dt.now().date()
    if _dt.now() >= _dt.combine(appt.appointment_date, _dt.min.time().replace(hour=0)) - timedelta(hours=24):
        flash('Appointments cannot be edited within 24 hours of the scheduled date.', 'warning')
        return redirect(url_for('customer.dashboard'))

    pets     = Pet.query.filter_by(user_id=current_user.id, is_active=True).all()
    services = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).all()

    # Blocked dates
    _boarding_svc = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).first()
    future_blocks = (ServiceBlock.query
        .filter(ServiceBlock.end_date >= today)
        .filter(ServiceBlock.service_type_id == _boarding_svc.id if _boarding_svc else False)
        .order_by(ServiceBlock.start_date.asc()).all()) if _boarding_svc else []

    blocked_dates = set()
    for b in future_blocks:
        d = b.start_date
        while d <= b.end_date:
            blocked_dates.add(d.isoformat())
            d += timedelta(days=1)
    blocked_dates_json = _json.dumps(sorted(blocked_dates))

    # Parse existing add-ons
    existing_addons = []
    if appt.notes and 'Add-ons:' in appt.notes:
        m = _re.search(r'Add-ons:\s*(.+)', appt.notes)
        if m:
            raw = m.group(1)
            if 'Spa Bath + Nail Trim' in raw:
                existing_addons.append('spa_bath_nails')
            elif 'Spa Bath' in raw:
                existing_addons.append('spa_bath')
            if 'Nail Trim' in raw and 'spa_bath_nails' not in existing_addons:
                existing_addons.append('nail_trim')

    base_notes = appt.notes or ''
    if 'Add-ons:' in base_notes:
        base_notes = base_notes[:base_notes.index('Add-ons:')].strip()

    if request.method == 'POST':
        try:
            date_str          = request.form.get('appointment_date')
            time_str          = request.form.get('appointment_time', '08:00')
            checkout_date_str = request.form.get('checkout_date', '').strip()
            pet_ids           = request.form.getlist('pet_ids')

            if not pet_ids:
                flash('Please select at least one pet.', 'danger')
                return redirect(url_for('customer.edit_appointment', appt_id=appt_id))

            appointment_date = datetime.strptime(date_str, '%Y-%m-%d').date()

            # Cutoff on new date
            if _dt.now() >= _dt.combine(appointment_date, _dt.min.time().replace(hour=0)) - timedelta(hours=24):
                flash('Cannot set a date within 24 hours of today.', 'warning')
                return redirect(url_for('customer.edit_appointment', appt_id=appt_id))

            # Block validation
            if date_str in blocked_dates:
                flash('The selected check-in date is unavailable due to a scheduled closure.', 'danger')
                return redirect(url_for('customer.edit_appointment', appt_id=appt_id))
            if checkout_date_str and checkout_date_str in blocked_dates:
                flash('The selected check-out date is unavailable due to a scheduled closure.', 'danger')
                return redirect(url_for('customer.edit_appointment', appt_id=appt_id))
            if checkout_date_str:
                checkout_date = datetime.strptime(checkout_date_str, '%Y-%m-%d').date()
                d = appointment_date
                while d <= checkout_date:
                    if d.isoformat() in blocked_dates:
                        flash(f'Your stay includes {d.strftime("%B %d")}, which falls within a scheduled closure.', 'danger')
                        return redirect(url_for('customer.edit_appointment', appt_id=appt_id))
                    d += timedelta(days=1)

            appointment_time = datetime.strptime(time_str, '%H:%M').time()
            start_datetime   = datetime.combine(appointment_date, appointment_time)

            end_datetime = None
            if checkout_date_str:
                checkout_date   = datetime.strptime(checkout_date_str, '%Y-%m-%d').date()
                pickup_time_str = request.form.get('pickup_time', '17:00')
                try:
                    pickup_time = datetime.strptime(pickup_time_str, '%H:%M').time()
                except ValueError:
                    pickup_time = datetime.strptime('17:00', '%H:%M').time()
                end_datetime = datetime.combine(checkout_date, pickup_time)

            addon_map = {
                'spa_bath_nails': 'Spa Bath + Nail Trim ($30)',
                'spa_bath':       'Spa Bath ($20)',
                'nail_trim':      'Nail Trim ($15)'
            }
            selected_addons = [addon_map[a] for a in request.form.getlist('addons') if a in addon_map]
            addon_note  = ('\nAdd-ons: ' + ', '.join(selected_addons)) if selected_addons else ''
            new_notes   = (request.form.get('notes', '').strip() + addon_note).strip() or None

            old_status = appt.status
            old_checkin  = appt.appointment_date
            old_checkout = appt.end_time.date() if appt.end_time else None
            new_checkout = end_datetime.date() if end_datetime else None

            # Flag for re-approval if the appointment was already confirmed
            # OR if the customer changed the check-in or check-out date
            date_changed = (old_checkin != appointment_date) or (old_checkout != new_checkout)
            was_confirmed = old_status == 'confirmed'

            appt.pet_id           = int(pet_ids[0])
            appt.appointment_date = appointment_date
            appt.start_time       = start_datetime
            appt.end_time         = end_datetime
            appt.notes            = new_notes
            appt.status           = 'pending'
            appt.needs_reapproval = was_confirmed or date_changed

            # Handle additional pets
            if len(pet_ids) > 1:
                siblings = Appointment.query.filter(
                    Appointment.user_id          == current_user.id,
                    Appointment.appointment_date == appt.appointment_date,
                    Appointment.id               != appt.id,
                    Appointment.status.in_(['pending', 'confirmed'])
                ).all()
                for s in siblings:
                    db.session.delete(s)
                for pid in pet_ids[1:]:
                    new_appt = Appointment(
                        user_id           = current_user.id,
                        pet_id            = int(pid),
                        service_type_id   = appt.service_type_id,
                        appointment_date  = appointment_date,
                        start_time        = start_datetime,
                        end_time          = end_datetime,
                        notes             = new_notes,
                        status            = 'pending',
                        needs_reapproval  = appt.needs_reapproval
                    )
                    db.session.add(new_appt)

            db.session.commit()

            # Audit log
            try:
                from app.audit_service import audit
                audit('appointment.edited', 'appointment', appt_id,
                      f'Appointment #{appt_id}',
                      f'Appointment #{appt_id} edited by customer {current_user.first_name} {current_user.last_name}')
            except Exception:
                pass

            # Staff SMS
            try:
                from app.sms_service import send_staff_alert
                pet_names = [Pet.query.get(int(pid)).name for pid in pet_ids if Pet.query.get(int(pid))]
                body = (
                    f"✏️ Booking updated by {current_user.first_name} {current_user.last_name}: "
                    f"{', '.join(pet_names)} — {appointment_date.strftime('%b %d')}"
                    f"{' to ' + end_datetime.strftime('%b %d') if end_datetime else ''}. "
                    f"Reset to pending — please re-approve."
                )
                send_staff_alert(body)
            except Exception as e:
                current_app.logger.error(f'Edit appt staff SMS failed: {e}')

            if old_status == 'confirmed':
                flash('Your booking has been updated and sent back to staff for re-approval.', 'success')
            else:
                flash('Your booking request has been updated.', 'success')
            return redirect(url_for('customer.dashboard'))

        except ValueError as e:
            flash(f'Invalid date or time format: {str(e)}', 'danger')
        except Exception as e:
            flash(f'Error updating appointment: {str(e)}', 'danger')
            db.session.rollback()

    return render_template('customer/edit_appointment.html',
                           appt=appt,
                           pets=pets,
                           services=services,
                           blocked_dates_json=blocked_dates_json,
                           future_blocks=future_blocks,
                           existing_addons=existing_addons,
                           base_notes=base_notes,
                           today=today)


# ── NEW: Customer self-service cancellation ───────────────────────────────────
@bp.route('/appointment/<int:appt_id>/cancel', methods=['POST'])
@login_required
def cancel_appointment(appt_id):
    """Allow customer to cancel a pending or confirmed boarding appointment.
    Respects the same 24-hour cutoff as edit. Notifies staff via SMS.
    """
    from datetime import timedelta
    from datetime import datetime as _dt
    from flask import current_app

    appt = Appointment.query.filter_by(id=appt_id).first_or_404()

    # Ownership check
    if appt.user_id != current_user.id:
        flash('Access denied.', 'danger')
        return redirect(url_for('customer.dashboard'))

    # Only pending or confirmed can be cancelled
    if appt.status not in ('pending', 'confirmed'):
        flash('This appointment cannot be cancelled.', 'warning')
        return redirect(url_for('customer.dashboard'))

    # 24-hour cutoff
    if _dt.now() >= _dt.combine(appt.appointment_date, _dt.min.time().replace(hour=0)) - timedelta(hours=24):
        flash('Appointments cannot be cancelled within 24 hours of the scheduled date. Please call us directly.', 'warning')
        return redirect(url_for('customer.dashboard'))

    old_status   = appt.status
    pet          = Pet.query.get(appt.pet_id)
    pet_name     = pet.name if pet else f'Pet #{appt.pet_id}'
    checkin_str  = appt.appointment_date.strftime('%b %d')
    checkout_str = appt.end_time.strftime('%b %d') if appt.end_time else None

    appt.status = 'cancelled'

    # Also cancel the linked Boarding record if it exists and hasn't been checked in
    linked_boarding = Boarding.query.filter(
        Boarding.pet_id == appt.pet_id,
        Boarding.check_in_date == appt.appointment_date,
        Boarding.status == 'active',
        Boarding.checked_in == False,
    ).first()
    if linked_boarding:
        linked_boarding.status = 'cancelled'

    db.session.commit()

    # Audit log
    try:
        from app.audit_service import audit
        audit('appointment.cancelled', 'appointment', appt_id,
              f'Appointment #{appt_id}',
              f'Appointment #{appt_id} cancelled by customer {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    # Staff SMS notification
    try:
        from app.sms_service import send_staff_alert
        body = (
            f"❌ Booking CANCELLED by {current_user.first_name} {current_user.last_name}: "
            f"{pet_name} — {checkin_str}"
            f"{' to ' + checkout_str if checkout_str else ''}."
            f" Was {old_status}."
        )
        send_staff_alert(body)
    except Exception as e:
        current_app.logger.error(f'Cancel appt staff SMS failed: {e}')

    flash('Your reservation has been cancelled. Contact us if you have any questions.', 'success')
    return redirect(url_for('customer.dashboard'))
# ── END NEW ───────────────────────────────────────────────────────────────────


@bp.route('/appointment/<int:appt_id>/acknowledge-cancel', methods=['POST'])
@login_required
def acknowledge_cancel(appt_id):
    """Customer dismisses a cancelled reservation from their upcoming view."""
    appt = Appointment.query.filter_by(id=appt_id, user_id=current_user.id).first_or_404()
    if appt.status != 'cancelled':
        flash('This reservation is not cancelled.', 'warning')
        return redirect(url_for('customer.dashboard'))
    appt.cancel_acknowledged = True
    db.session.commit()
    flash('Reservation removed from your upcoming list.', 'success')
    return redirect(url_for('customer.dashboard'))


@bp.route('/appointment/<int:appt_id>/notify-cancel-sms', methods=['POST'])
@login_required
def notify_cancel_sms(appt_id):
    """Send the customer an SMS confirming their appointment was cancelled."""
    from flask import current_app
    appt = Appointment.query.filter_by(id=appt_id, user_id=current_user.id).first_or_404()
    if appt.status != 'cancelled':
        flash('This reservation is not cancelled.', 'warning')
        return redirect(url_for('customer.dashboard'))
    if not current_user.phone:
        flash('No phone number on file — please update your profile.', 'warning')
        return redirect(url_for('customer.dashboard'))
    try:
        from app.sms_service import _send
        pet_name = appt.pet.name if appt.pet else 'your pet'
        svc_name = appt.service_type.name if appt.service_type else 'appointment'
        date_str = appt.appointment_date.strftime('%A, %B %d') if appt.appointment_date else 'your scheduled date'
        body = (
            f"Hi {current_user.first_name}, your {svc_name} for {pet_name} on {date_str} "
            f"has been cancelled. Please contact us to reschedule. — Ruff Life Retreat"
        )
        sent = _send(current_user.phone, body, user_id=current_user.id)
        if sent:
            flash('Cancellation confirmation sent to your phone.', 'success')
        else:
            flash('Could not send SMS — please check your phone number or contact us directly.', 'warning')
    except Exception as e:
        current_app.logger.error(f'notify_cancel_sms error: {e}')
        flash('SMS send failed. Please contact us directly.', 'danger')
    return redirect(url_for('customer.dashboard'))