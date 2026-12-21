from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, make_response
from flask_login import login_required, current_user
from functools import wraps
from app import db
from app.models import User, Pet, Appointment, ServiceType, ServiceBlock, DaycareEnrollment, DaycareAttendance, DaycareWaitlist, Boarding, OpsNote
from datetime import datetime, timedelta
from sqlalchemy import and_
import os

bp = Blueprint('admin', __name__, url_prefix='/admin')

def _fmt_t(t):
    """Convert 'HH:MM' string or time/datetime object to '2:30 PM' format."""
    if not t:
        return ''
    try:
        if isinstance(t, str):
            return datetime.strptime(str(t)[:5], '%H:%M').strftime('%I:%M %p').lstrip('0')
        return t.strftime('%I:%M %p').lstrip('0')
    except Exception:
        return str(t)

def admin_required(f):
    """Full admin access only."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_admin:
            flash('Access denied.', 'danger')
            return redirect(url_for('public.index'))
        return f(*args, **kwargs)
    return decorated_function


def staff_required(f):
    """Allows both full admins (is_admin=True) and read-only staff (role='staff')."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not (current_user.is_admin or getattr(current_user, 'role', '') == 'staff'):
            flash('Access denied.', 'danger')
            return redirect(url_for('public.index'))
        return f(*args, **kwargs)
    return decorated_function

@bp.route('/daily-log', methods=['GET'])
@login_required
@staff_required
def daily_log():
    """View daily log entries."""
    from app.models import DailyLog, DailyLogPetFlag, Boarding, DaycareAttendance
    from datetime import date, timedelta

    today    = date.today()
    # Last 14 days of entries
    entries  = (DailyLog.query
                .filter(DailyLog.log_date >= today - timedelta(days=14))
                .order_by(DailyLog.log_date.desc())
                .all())

    # Today's active pets (for flagging)
    todays_boarders = Boarding.query.filter(
        Boarding.check_in_date  <= today,
        Boarding.check_out_date >= today,
        Boarding.status == 'active'
    ).all()

    todays_daycare = (DaycareAttendance.query
        .filter(DaycareAttendance.check_out_time == None)
        .all())

    todays_pets = []
    seen = set()
    for b in todays_boarders:
        if b.pet_id not in seen:
            todays_pets.append({'pet': b.pet, 'service': 'Boarding'})
            seen.add(b.pet_id)
    for a in todays_daycare:
        if a.enrollment and a.enrollment.pet_id not in seen:
            todays_pets.append({'pet': a.enrollment.pet, 'service': 'Daycare'})
            seen.add(a.enrollment.pet_id)

    # Today's existing entry if any
    today_entry = DailyLog.query.filter_by(
        log_date=today, author_id=current_user.id
    ).first()

    return render_template('admin/daily_log.html',
        today=today,
        entries=entries,
        todays_pets=todays_pets,
        today_entry=today_entry)


@bp.route('/daily-log/save', methods=['POST'])
@login_required
@admin_required
def save_daily_log():
    """Save or update today's daily log entry."""
    from app.models import DailyLog, DailyLogPetFlag
    from datetime import date

    today = date.today()

    # Get or create today's entry for this staff member
    entry = DailyLog.query.filter_by(log_date=today, author_id=current_user.id).first()
    if not entry:
        entry = DailyLog(log_date=today, author_id=current_user.id)
        db.session.add(entry)

    entry.notes     = request.form.get('notes', '').strip()
    entry.incidents = request.form.get('incidents', '').strip()
    entry.staffing  = request.form.get('staffing', '').strip()

    db.session.flush()

    # Replace pet flags
    DailyLogPetFlag.query.filter_by(log_id=entry.id).delete()

    pet_ids    = request.form.getlist('flagged_pet_ids')
    flag_types = request.form.getlist('flag_types')
    flag_notes = request.form.getlist('flag_notes')

    for i, pid in enumerate(pet_ids):
        if not pid:
            continue
        flag = DailyLogPetFlag(
            log_id    = entry.id,
            pet_id    = int(pid),
            flag_type = flag_types[i] if i < len(flag_types) else 'needs_followup',
            note      = flag_notes[i] if i < len(flag_notes) else ''
        )
        db.session.add(flag)

    db.session.commit()
    flash("Today's log saved.", 'success')
    return redirect(url_for('admin.daily_log'))


@bp.route('/chat', methods=['POST'])
@login_required
@admin_required
def staff_chat():
    """AI chat endpoint for staff — grounded in KB articles."""
    import json
    from app.chat_service import chat_staff

    data    = request.get_json() or {}
    message = data.get('message', '').strip()
    history = data.get('history', [])

    if not message:
        return json.dumps({'error': 'No message provided'}), 400, {'Content-Type': 'application/json'}

    try:
        reply = chat_staff(message, history)
        return json.dumps({'reply': reply}), 200, {'Content-Type': 'application/json'}
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f'Staff chat error: {e}')
        return json.dumps({'error': str(e)}), 500, {'Content-Type': 'application/json'}


@bp.route('/dashboard')
@login_required
@admin_required
def dashboard():
    total_customers = User.query.filter_by(role='customer', is_active=True).count()



    total_pets = Pet.query.filter_by(is_active=True).count()
    total_appointments = Appointment.query.count()
    pending_count = Appointment.query.filter_by(status='pending').count()
    
    today = datetime.now().date()
    start_of_week = today - timedelta(days=today.weekday())
    end_of_week = start_of_week + timedelta(days=6)
    
    week_offset = request.args.get('week', 0, type=int)
    start_of_week = start_of_week + timedelta(weeks=week_offset)
    end_of_week = start_of_week + timedelta(days=6)
    
    week_appointments = Appointment.query.filter(
        and_(
            Appointment.appointment_date >= start_of_week,
            Appointment.appointment_date <= end_of_week
        )
    ).order_by(Appointment.appointment_date, Appointment.start_time).all()
    
    appointments_by_day = {}
    for i in range(7):
        day = start_of_week + timedelta(days=i)
        appointments_by_day[day] = [
            appt for appt in week_appointments 
            if appt.appointment_date == day
        ]

    # Build daycare pets per day based on enrollment schedule flags
    day_attr_map = {0: 'monday', 1: 'tuesday', 2: 'wednesday', 3: 'thursday', 4: 'friday', 5: 'saturday', 6: 'sunday'}
    active_enrollments = DaycareEnrollment.query.filter_by(active=True).all()
    daycare_by_day = {}
    for i in range(7):
        day = start_of_week + timedelta(days=i)
        day_attr = day_attr_map.get(day.weekday())
        if day_attr:
            daycare_by_day[day] = [e for e in active_enrollments if getattr(e, day_attr)]
        else:
            daycare_by_day[day] = []

    recent_appointments = Appointment.query.order_by(
        Appointment.appointment_date.desc()
    ).limit(10).all()

    # Active staff notices not dismissed by current user
    from app.models import StaffNotice
    from datetime import datetime as dt
    all_notices = StaffNotice.query.filter(
        StaffNotice.expires_at > dt.now()
    ).order_by(StaffNotice.priority.desc(), StaffNotice.created_at.desc()).all()
    notices = [n for n in all_notices if not n.is_dismissed_by(current_user.id)]

    return render_template('admin/dashboard.html',
                         total_customers=total_customers,
                         total_pets=total_pets,
                         total_appointments=total_appointments,
                         pending_count=pending_count,
                         appointments_by_day=appointments_by_day,
                         daycare_by_day=daycare_by_day,
                         week_offset=week_offset,
                         start_of_week=start_of_week,
                         end_of_week=end_of_week,
                         today=today,
                         recent_appointments=recent_appointments,
                         notices=notices)

@bp.route('/users')
@login_required
@admin_required
def users():
    users = User.query.filter(User.role.in_(['staff', 'admin'])).order_by(User.last_name, User.first_name).all()
    return render_template('admin/users.html', users=users)

@bp.route('/users/<int:user_id>/archive', methods=['POST'])
@login_required
@admin_required
def archive_user(user_id):
    user = User.query.get_or_404(user_id)
    user.is_active = False
    user.archived_at = datetime.now()
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('user.archived', 'user', user_id,
              f'{user.first_name} {user.last_name}',
              f'User {user.first_name} {user.last_name} archived by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'User {user.first_name} {user.last_name} has been archived.', 'success')
    return redirect(url_for('admin.users'))

@bp.route('/pets')
@login_required
@admin_required
def pets():
    pets = Pet.query.filter_by(is_active=True).order_by(Pet.name).all()
    return render_template('admin/pets.html', pets=pets)

@bp.route('/pets/<int:pet_id>/archive', methods=['POST'])
@login_required
@admin_required
def archive_pet(pet_id):
    pet = Pet.query.get_or_404(pet_id)
    pet.is_active = False
    pet.archived_at = datetime.now()
    db.session.commit()
    flash(f'Pet {pet.name} has been archived.', 'success')
    return redirect(url_for('admin.pets'))

@bp.route('/appointments')
@login_required
@admin_required
def appointments():
    appointments = Appointment.query.filter_by(archived=False).order_by(Appointment.appointment_date.desc()).all()
    return render_template('admin/appointments.html', appointments=appointments)

@bp.route('/appointments/<int:appt_id>/complete', methods=['POST'])
@login_required
@admin_required
def complete_appointment(appt_id):
    appt = Appointment.query.get_or_404(appt_id)
    appt.status = 'completed'
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('appointment.completed', 'appointment', appt_id, f'Appointment #{appt.id}',
              f'Appointment #{appt.id} marked completed by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Appointment {appt.id} marked as completed.', 'success')
    return redirect(url_for('admin.appointments'))


@bp.route('/appointments/<int:appt_id>/approve', methods=['POST'])
@login_required
@admin_required
def approve_appointment(appt_id):
    appt = Appointment.query.get_or_404(appt_id)
    appt.status = 'confirmed'
    appt.needs_reapproval = False
    db.session.commit()

    # If this is a boarding appointment, auto-create the Boarding record
    # so it appears on the boarding dashboard regardless of which page approved it
    try:
        if appt.service_type and 'boarding' in appt.service_type.name.lower():
            existing = Boarding.query.filter_by(
                pet_id=appt.pet_id, status='active'
            ).filter(
                Boarding.check_in_date == appt.appointment_date
            ).first()

            if not existing:
                check_out_date = appt.end_time.date() if appt.end_time else appt.appointment_date
                check_in_time  = appt.start_time.strftime('%H:%M') if appt.start_time else '08:00'
                check_out_time = appt.end_time.strftime('%H:%M') if appt.end_time else '17:00'

                # Copy add-ons from appointment notes → special_notes
                _appt_addons, _ = _parse_addons_from_notes(appt.notes or '', structured_only=True)
                _sn = None
                if _appt_addons:
                    _sn = 'Add-ons: ' + ', '.join(_appt_addons)

                booking = Boarding(
                    pet_id         = appt.pet_id,
                    user_id        = appt.user_id,
                    check_in_date  = appt.appointment_date,
                    check_in_time  = check_in_time,
                    check_out_date = check_out_date,
                    check_out_time = check_out_time,
                    special_notes  = _sn,
                    status         = 'active',
                    booking_number = _next_board_number()
                )
                db.session.add(booking)
                db.session.commit()

                # Send confirmation SMS
                try:
                    from app.sms_service import _normalize_phone
                    from app.models import SmsMessage
                    from twilio.rest import Client
                    from app.settings_service import sms_enabled
                    owner = appt.user
                    if owner and owner.phone and sms_enabled('sms_boarding_approval'):
                        def _fmt_t(t):
                            try:
                                from datetime import datetime as _dt
                                return _dt.strptime(str(t)[:5], '%H:%M').strftime('%I:%M %p').lstrip('0')
                            except Exception:
                                return str(t)
                        to_e164     = _normalize_phone(owner.phone)
                        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
                        from app.settings_service import get_business_setting as _gbiz
                        _tpl = _biz_setting('sms_tpl_booking_approved')
                        body = _tpl.format(
                            first_name     = owner.first_name,
                            pet_name       = appt.pet.name,
                            booking_number = booking.booking_number,
                            check_in_date  = appt.appointment_date.strftime('%a, %b %d'),
                            check_in_time  = _fmt_t(check_in_time),
                            check_out_date = check_out_date.strftime('%a, %b %d'),
                            check_out_time = _fmt_t(check_out_time),
                            business_name  = _gbiz('business_name', 'Ruff Life Retreat'),
                        )
                        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                                         current_app.config.get('TWILIO_AUTH_TOKEN'))
                        message = client.messages.create(body=body, from_=from_number, to=to_e164)
                        log = SmsMessage(user_id=owner.id, direction='outbound',
                                         from_number=from_number, to_number=to_e164,
                                         body=body, twilio_sid=message.sid, is_read=True)
                        db.session.add(log)
                        db.session.commit()
                except Exception as sms_err:
                    current_app.logger.error(f'SMS failed on appointment approval {appt_id}: {sms_err}')

                flash(f'Appointment #{appt.id} approved and boarding reservation created.', 'success')
                return redirect(url_for('admin.appointments'))
    except Exception as e:
        current_app.logger.error(f'Failed to auto-create boarding record for appt {appt_id}: {e}')

    try:
        from app.audit_service import audit
        audit('appointment.approved', 'appointment', appt_id, f'Appointment #{appt.id}',
              f'Appointment #{appt.id} approved by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Appointment #{appt.id} approved.', 'success')
    return redirect(url_for('admin.appointments'))

@bp.route('/appointments/<int:appt_id>/cancel', methods=['POST'])
@login_required
@admin_required
def cancel_appointment(appt_id):
    appt = Appointment.query.get_or_404(appt_id)
    appt.status = 'cancelled'
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('appointment.cancelled', 'appointment', appt_id, f'Appointment #{appt.id}',
              f'Appointment #{appt.id} cancelled by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Appointment {appt.id} cancelled.', 'warning')
    return redirect(url_for('admin.appointments'))

@bp.route('/service-types')
@login_required
@admin_required
def service_types():
    types = ServiceType.query.all()
    return render_template('admin/service_types.html', service_types=types)

@bp.route('/service-types/create', methods=['POST'])
@login_required
@admin_required
def create_service_type():
    name = request.form.get('name')
    price = request.form.get('price', type=float)
    duration = request.form.get('duration', type=int)

    if not name or price is None:
        flash('Name and price are required.', 'danger')
        return redirect(url_for('admin.service_types'))

    service_type = ServiceType(name=name, base_price=price,
                               duration_minutes=duration or 60)
    db.session.add(service_type)
    db.session.commit()
    flash(f'Service "{name}" created.', 'success')
    return redirect(url_for('admin.service_types'))


@bp.route('/service-types/<int:service_id>/update', methods=['POST'])
@login_required
@admin_required
def update_service_type(service_id):
    svc = ServiceType.query.get_or_404(service_id)
    svc.name             = request.form.get('name', '').strip() or svc.name
    price                = request.form.get('base_price', '').strip()
    svc.base_price       = float(price) if price else svc.base_price
    duration             = request.form.get('duration_minutes', '').strip()
    svc.duration_minutes = int(duration) if duration else svc.duration_minutes
    svc.description      = request.form.get('description', '').strip() or None
    db.session.commit()
    flash(f'"{svc.name}" updated.', 'success')
    return redirect(url_for('admin.service_types'))


@bp.route('/service-types/<int:service_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_service_type(service_id):
    svc = ServiceType.query.get_or_404(service_id)
    # Check if any appointments use this service type
    appt_count = Appointment.query.filter_by(service_type_id=service_id).count()
    if appt_count > 0:
        flash(f'Cannot delete "{svc.name}" — {appt_count} appointment(s) reference it.', 'danger')
        return redirect(url_for('admin.service_types'))
    name = svc.name
    db.session.delete(svc)
    db.session.commit()
    flash(f'"{name}" deleted.', 'success')
    return redirect(url_for('admin.service_types'))

@bp.route('/blocks')
@login_required
@admin_required
def blocks():
    blocks = ServiceBlock.query.all()
    service_types = ServiceType.query.all()
    return render_template('admin/blocks.html', blocks=blocks, service_blocks=blocks, service_types=service_types)

@bp.route('/blocks/create', methods=['POST'])
@login_required
@admin_required
def create_block():
    service_type_id = request.form.get('service_type_id', type=int)
    start_date = request.form.get('start_date')
    end_date = request.form.get('end_date')
    reason = request.form.get('reason')
    
    if not service_type_id or not start_date or not end_date:
        flash('All fields are required.', 'danger')
        return redirect(url_for('admin.blocks'))
    
    try:
        start = datetime.strptime(start_date, '%Y-%m-%d').date()
        end = datetime.strptime(end_date, '%Y-%m-%d').date()
    except ValueError:
        flash('Invalid date format.', 'danger')
        return redirect(url_for('admin.blocks'))
    
    if end < start:
        flash('End date must be after start date.', 'danger')
        return redirect(url_for('admin.blocks'))
    
    service_type = ServiceType.query.get_or_404(service_type_id)
    block = ServiceBlock(service_type_id=service_type_id, start_date=start, end_date=end, reason=reason)
    db.session.add(block)
    db.session.commit()
    flash(f'Service block created for {service_type.name}.', 'success')
    return redirect(url_for('admin.blocks'))

@bp.route('/blocks/<int:block_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_block(block_id):
    block = ServiceBlock.query.get_or_404(block_id)
    service_name = block.service_type.name
    db.session.delete(block)
    db.session.commit()
    flash(f'Service block for {service_name} deleted.', 'success')
    return redirect(url_for('admin.blocks'))

@bp.route('/daycare/dashboard')
@login_required
@staff_required
def daycare_dashboard():
    """Daycare management dashboard"""
    # Get all daycare enrollments
    enrollments = (DaycareEnrollment.query
        .filter_by(active=True)
        .join(Pet, DaycareEnrollment.pet_id == Pet.id)
        .order_by(Pet.name)
        .all())
    
    # Calculate today's attendance
    today = datetime.now().date()
    all_today = DaycareAttendance.query.filter(
        DaycareAttendance.check_in_time >= datetime.combine(today, datetime.min.time()),
        DaycareAttendance.check_in_time <= datetime.combine(today, datetime.max.time())
    ).all()

    # Split into currently checked in vs completed visits
    all_today = [a for a in all_today if a is not None]
    checked_in       = [a for a in all_today if a.check_out_time is None]
    todays_attendance = [a for a in all_today if a.check_out_time is not None]

    # Pets checked in on a PREVIOUS day and never checked out (missed checkouts)
    missed_checkouts = DaycareAttendance.query.filter(
        DaycareAttendance.check_out_time == None,
        DaycareAttendance.check_in_time < datetime.combine(today, datetime.min.time()),
        DaycareAttendance.waived != True,
    ).order_by(DaycareAttendance.check_in_time.asc()).all()

    # Map enrollment_id -> attendance_id for pets currently checked in
    # Used by the admin Check Out button in the enrollments table
    checked_in_by_enrollment = {
        a.enrollment_id: a.id
        for a in checked_in
        if a.id is not None
    }
    
    # Get pending waitlist
    pending_waitlist = DaycareWaitlist.query.filter_by(contacted=False).order_by(
        DaycareWaitlist.submitted_date.asc()
    ).all()
    
    # Get contacted waitlist
    contacted_waitlist = DaycareWaitlist.query.filter_by(contacted=True).order_by(
        DaycareWaitlist.submitted_date.desc()
    ).all()
    
    # Get all waitlist for total count
    all_waitlist = DaycareWaitlist.query.all()
    
    # Upcoming service blocks for daycare (next 60 days)
    from app.models import ServiceBlock, ServiceType
    from datetime import timedelta
    daycare_service = ServiceType.query.filter(
        ServiceType.name.ilike('%daycare%')
    ).first()
    upcoming_blocks = []
    if daycare_service:
        upcoming_blocks = (ServiceBlock.query
            .filter_by(service_type_id=daycare_service.id)
            .filter(ServiceBlock.end_date >= today)
            .order_by(ServiceBlock.start_date.asc())
            .limit(10).all())

    # Daycare 2-week calendar (boarding-style)
    import json as _json
    dc_offset = request.args.get('dc_offset', 0, type=int)
    dc_offset = max(0, dc_offset)
    monday_start = today - timedelta(days=today.weekday())
    cal_start = monday_start + timedelta(weeks=dc_offset * 2)
    cal_end   = cal_start + timedelta(days=13)

    # Closure dates within this window
    closure_dates_set = set()
    if daycare_service:
        blocks_in_range = (ServiceBlock.query
            .filter_by(service_type_id=daycare_service.id)
            .filter(ServiceBlock.end_date >= cal_start)
            .filter(ServiceBlock.start_date <= cal_end)
            .all())
        for blk in blocks_in_range:
            bd = blk.start_date
            while bd <= blk.end_date:
                if cal_start <= bd <= cal_end:
                    closure_dates_set.add(bd)
                bd += timedelta(days=1)

    _day_fields   = {0: 'monday', 1: 'tuesday', 2: 'wednesday', 3: 'thursday', 4: 'friday', 5: 'saturday', 6: 'sunday'}
    _walkin_fields = {0: 'monday', 1: 'tuesday', 2: 'wednesday', 3: 'thursday', 4: 'friday', 5: 'saturday', 6: 'sunday'}
    daycare_cal_dates       = {}  # date_str -> [pet names]  (Jinja highlighting)
    daycare_cal_detail_data = {}  # date_str -> {pets, is_closed, count}  (JS modal)
    from app.settings_service import get_setting as _gs_cal
    _regular_daycare_rate = float(_gs_cal('daycare_rate_regular') or 30)

    for _offset in range(14):
        d   = cal_start + timedelta(days=_offset)
        dow = d.weekday()
        ds        = d.isoformat()
        is_closed = d in closure_dates_set

        # Regular enrolled pets (Mon–Thu only)
        day_pets = []
        if dow in _day_fields:
            field    = _day_fields[dow]
            day_pets = [e for e in enrollments if getattr(e, field)]

        # Walk-in enrollments for this specific date (Mon–Fri)
        walkin_field = _walkin_fields[dow]
        day_walkins = (DaycareEnrollment.query
                       .filter_by(active=False, is_walkin=True)
                       .filter(DaycareEnrollment.enrollment_date == d)
                       .join(Pet, DaycareEnrollment.pet_id == Pet.id)
                       .order_by(Pet.name).all())
        # Walk-ins are already scoped to a specific date via enrollment_date == d,
        # so no day-of-week flag check is needed here.

        all_day_pets = day_pets + day_walkins

        if all_day_pets and not is_closed:
            daycare_cal_dates[ds] = [e.pet.name for e in all_day_pets]
        daycare_cal_detail_data[ds] = {
            'pets': [
                {
                    'name':          e.pet.name,
                    'breed':         e.pet.breed or 'Dog',
                    'owner':         f'{e.pet.owner.first_name} {e.pet.owner.last_name}',
                    'special_rate':  float(e.special_rate) if e.special_rate else None,
                    'regular_rate':  _regular_daycare_rate if e.is_walkin else None,
                    'enrollment_id': e.id,
                    'is_checked_in': e.id in checked_in_by_enrollment,
                    'is_walkin':     bool(e.is_walkin),
                }
                for e in all_day_pets
            ],
            'is_closed': is_closed,
            'count':     len(all_day_pets),
        }

    dc_weeks = [
        [cal_start + timedelta(days=i)     for i in range(7)],
        [cal_start + timedelta(days=7 + i) for i in range(7)],
    ]

    # Pending daycare visit requests (from customer portal)
    from app.models import ServiceType as _ST3
    _daycare_svc = _ST3.query.filter(_ST3.name.ilike('%daycare%')).first()
    pending_daycare_requests = []
    expected_today = []
    if _daycare_svc:
        pending_daycare_requests = (Appointment.query
            .filter_by(service_type_id=_daycare_svc.id, status='pending')
            .order_by(Appointment.appointment_date.asc())
            .all())

        # Confirmed daycare visits for today that haven't been checked in yet
        confirmed_today = (Appointment.query
            .filter_by(service_type_id=_daycare_svc.id,
                       status='confirmed',
                       appointment_date=today)
            .all())
        # Only include those without an existing open attendance record today
        for appt in confirmed_today:
            walkin_enr = DaycareEnrollment.query.filter_by(
                pet_id=appt.pet_id, is_walkin=True
            ).first()
            if walkin_enr:
                already_in = DaycareAttendance.query.filter(
                    DaycareAttendance.enrollment_id == walkin_enr.id,
                    db.func.date(DaycareAttendance.check_in_time) == today,
                ).first()
                if not already_in:
                    expected_today.append({'appt': appt, 'enrollment': walkin_enr})
            else:
                # Enrollment created at approval; include so staff know it's expected
                expected_today.append({'appt': appt, 'enrollment': None})

    return render_template('admin/daycare_dashboard.html',
                         enrollments=enrollments,
                         checked_in=checked_in,
                         checked_in_by_enrollment=checked_in_by_enrollment,
                         todays_attendance=todays_attendance,
                         today_attendance=checked_in + todays_attendance,
                         pending_waitlist=pending_waitlist,
                         contacted_waitlist=contacted_waitlist,
                         all_waitlist=all_waitlist,
                         upcoming_blocks=upcoming_blocks,
                         dc_offset=dc_offset,
                         dc_weeks=dc_weeks,
                         daycare_cal_dates=daycare_cal_dates,
                         daycare_cal_detail=_json.dumps(daycare_cal_detail_data),
                         pending_daycare_requests=pending_daycare_requests,
                         expected_today=expected_today,
                         missed_checkouts=missed_checkouts,
                         now=datetime.now(),
                         today=today)


@bp.route('/daycare/enroll', methods=['GET', 'POST'])
@login_required
@admin_required
def daycare_enroll():
    """Enroll a pet in daycare"""
    if request.method == 'POST':
        pet_id    = request.form.get('pet_id', type=int)
        monday    = bool(request.form.get('monday'))
        tuesday   = bool(request.form.get('tuesday'))
        wednesday = bool(request.form.get('wednesday'))
        thursday  = bool(request.form.get('thursday'))
        friday    = bool(request.form.get('friday'))
        saturday  = bool(request.form.get('saturday'))
        sunday    = bool(request.form.get('sunday'))
        notes     = request.form.get('notes', '')

        if not pet_id or not any([monday, tuesday, wednesday, thursday, friday, saturday, sunday]):
            flash('Please select pet and at least one day.', 'danger')
            return redirect(url_for('admin.daycare_enroll'))

        pet = Pet.query.get_or_404(pet_id)
        enrollment = DaycareEnrollment(
            pet_id=pet_id,
            enrollment_date=datetime.now().date(),
            monday=monday,
            tuesday=tuesday,
            wednesday=wednesday,
            thursday=thursday,
            friday=friday,
            saturday=saturday,
            sunday=sunday,
            notes=notes,
            active=True
        )
        db.session.add(enrollment)
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('daycare.enrolled', 'daycare_enrollment', enrollment.id, pet.name,
                  f'{pet.name} enrolled in daycare by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'{pet.name} enrolled in daycare.', 'success')
        return redirect(url_for('admin.daycare_dashboard'))

    pets = Pet.query.filter_by(is_active=True).order_by(Pet.name).all()
    return render_template('admin/daycare_enroll.html', pets=pets)
@bp.route('/daycare/enrollment/<int:enrollment_id>/checkin', methods=['POST'])
@login_required
@admin_required
def daycare_checkin(enrollment_id):
    """Admin manual check-in for a daycare pet."""
    enrollment  = DaycareEnrollment.query.get_or_404(enrollment_id)
    pet         = enrollment.pet
    owner       = pet.owner
    check_in_time = datetime.now()

    # Capture owner data before any commit
    owner_phone = owner.phone if owner else None
    owner_id    = owner.id if owner else None
    pet_name    = pet.name
    time_str    = check_in_time.strftime('%I:%M %p')

    # Check not already checked in today
    from datetime import date
    existing = DaycareAttendance.query.filter(
        DaycareAttendance.enrollment_id == enrollment_id,
        db.func.date(DaycareAttendance.check_in_time) == date.today(),
        DaycareAttendance.check_out_time.is_(None)
    ).first()
    if existing:
        flash(f'{pet_name} is already checked in.', 'warning')
        return redirect(url_for('admin.daycare_dashboard'))

    attendance = DaycareAttendance(
        enrollment_id = enrollment_id,
        check_in_time = check_in_time
    )
    db.session.add(attendance)
    db.session.flush()
    attendance_id = attendance.id
    db.session.commit()

    # Auto-assign play group
    try:
        from app.models import PlayGroup
        weight = float(pet.weight) if pet.weight else 0
        size   = 'small' if weight < 25 else ('medium' if weight <= 50 else 'large')
        temp   = pet.temperament or 'calm'
        group  = (PlayGroup.query.filter_by(size_category=size, temperament=temp, active=True).first()
                  or PlayGroup.query.filter_by(size_category=size, temperament='mixed', active=True).first()
                  or PlayGroup.query.filter_by(size_category=size, active=True).first())
        if group:
            DaycareAttendance.query.filter_by(id=attendance_id).update({'play_group_id': group.id})
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Play group assign failed on admin check-in: {e}')



    try:
        from app.audit_service import audit
        audit('daycare.checkin', 'daycare_attendance', attendance_id, pet_name,
              f'{pet_name} checked in to daycare at {time_str} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{pet_name} checked in at {time_str}.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/visit/<int:appt_id>/approve', methods=['POST'])
@login_required
@staff_required
def daycare_visit_approve(appt_id):
    """Approve a customer's single-day daycare visit request."""
    appt = Appointment.query.get_or_404(appt_id)
    appt.status = 'confirmed'

    # Find or create a walk-in enrollment for this pet
    enrollment = DaycareEnrollment.query.filter_by(
        pet_id=appt.pet_id, is_walkin=True
    ).first()
    if not enrollment:
        enrollment = DaycareEnrollment(
            pet_id=appt.pet_id,
            enrollment_date=appt.appointment_date,
            active=False,
            is_walkin=True,
        )
        db.session.add(enrollment)
    else:
        # Update enrollment_date so the calendar shows this pet on the correct day
        enrollment.enrollment_date = appt.appointment_date

    db.session.commit()

    # SMS confirmation to customer
    try:
        from app.sms_service import _send
        owner = appt.user
        if owner and owner.phone:
            _send(
                owner.phone,
                f'✅ Hi {owner.first_name}, your daycare visit for {appt.pet.name} on '
                f'{appt.appointment_date.strftime("%A, %b %d")} has been approved! '
                f'Drop-off is 7–9 AM. — Ruff Life Retreat',
                user_id=owner.id,
            )
    except Exception as e:
        current_app.logger.warning(f'SMS failed on daycare visit approval: {e}')

    try:
        from app.audit_service import audit
        audit('daycare.visit_approved', 'appointment', appt.id, appt.pet.name,
              f'Daycare visit for {appt.pet.name} on {appt.appointment_date} approved by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    flash(f'Daycare visit for {appt.pet.name} on {appt.appointment_date.strftime("%b %d")} approved.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/enrollment/<int:enrollment_id>/cancel-walkin', methods=['POST'])
@login_required
@staff_required
def cancel_daycare_walkin(enrollment_id):
    """Cancel an approved walk-in daycare visit — removes the enrollment and cancels the appointment."""
    enrollment = DaycareEnrollment.query.get_or_404(enrollment_id)
    if not enrollment.is_walkin:
        flash('This is not a walk-in enrollment.', 'warning')
        return redirect(url_for('admin.daycare_dashboard'))

    # Cancel the matching confirmed appointment (if any)
    from app.models import ServiceType as _ST_cw
    _daycare_svc = _ST_cw.query.filter(_ST_cw.name.ilike('%daycare%')).first()
    appt = None
    if _daycare_svc and enrollment.enrollment_date:
        appt = Appointment.query.filter_by(
            pet_id=enrollment.pet_id,
            service_type_id=_daycare_svc.id,
            appointment_date=enrollment.enrollment_date,
            status='confirmed',
        ).first()
        if appt:
            appt.status = 'cancelled'

    pet_name = enrollment.pet.name
    date_str = enrollment.enrollment_date.strftime('%b %d') if enrollment.enrollment_date else ''
    db.session.delete(enrollment)
    db.session.commit()

    # Optional SMS to customer
    try:
        if appt:
            from app.sms_service import _send
            owner = appt.user
            if owner and owner.phone:
                _send(
                    owner.phone,
                    f'Hi {owner.first_name}, your daycare visit for {pet_name} on '
                    f'{appt.appointment_date.strftime("%A, %b %d")} has been cancelled. '
                    f'Please call us to reschedule. — Ruff Life Retreat',
                    user_id=owner.id,
                )
    except Exception as e:
        current_app.logger.warning(f'SMS failed on daycare walkin cancel: {e}')

    try:
        from app.audit_service import audit
        audit('daycare.walkin_cancelled', 'enrollment', enrollment_id, pet_name,
              f'Walk-in daycare for {pet_name} on {date_str} cancelled by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    flash(f'Daycare visit for {pet_name} on {date_str} has been cancelled.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/visit/<int:appt_id>/deny', methods=['POST'])
@login_required
@staff_required
def daycare_visit_deny(appt_id):
    """Deny a customer's single-day daycare visit request."""
    appt = Appointment.query.get_or_404(appt_id)
    reason = request.form.get('reason', '').strip()
    appt.status = 'cancelled'
    db.session.commit()

    try:
        from app.sms_service import _send
        owner = appt.user
        if owner and owner.phone:
            reason_clause = f' {reason}' if reason else ' Please call us to find another date.'
            _send(
                owner.phone,
                f'Hi {owner.first_name}, unfortunately we aren\'t able to accommodate a daycare visit for {appt.pet.name} '
                f'on {appt.appointment_date.strftime("%A, %b %d")}.{reason_clause} — Ruff Life Retreat',
                user_id=owner.id,
            )
    except Exception as e:
        current_app.logger.warning(f'SMS failed on daycare visit denial: {e}')

    flash(f'Daycare visit request for {appt.pet.name} on {appt.appointment_date.strftime("%b %d")} denied.', 'warning')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/walkin', methods=['POST'])
@login_required
@staff_required
def daycare_walkin():
    """Staff-side regular daycare add: 'expected' creates enrollment, 'checkin' also checks in immediately."""
    import json as _json
    from datetime import date as _date

    try:
        data    = request.get_json(silent=True) or {}
        pet_id  = int(data.get('pet_id', 0))
        action  = data.get('action', 'checkin')   # 'expected' or 'checkin'
        date_str = data.get('date', '')
        visit_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else _date.today()
    except Exception as e:
        return {'ok': False, 'error': str(e)}, 400

    pet = Pet.query.get(pet_id)
    if not pet:
        return {'ok': False, 'error': 'Pet not found'}, 404

    # Find or create walk-in enrollment, always updating enrollment_date to this visit
    enrollment = DaycareEnrollment.query.filter_by(pet_id=pet.id, is_walkin=True).first()
    if not enrollment:
        enrollment = DaycareEnrollment(
            pet_id=pet.id,
            enrollment_date=visit_date,
            active=False,
            is_walkin=True,
        )
        db.session.add(enrollment)
    else:
        enrollment.enrollment_date = visit_date
    db.session.flush()

    if action == 'checkin':
        # Prevent double check-in on the same day
        existing = DaycareAttendance.query.filter(
            DaycareAttendance.enrollment_id == enrollment.id,
            db.func.date(DaycareAttendance.check_in_time) == visit_date,
            DaycareAttendance.check_out_time.is_(None),
        ).first()
        if existing:
            db.session.rollback()
            return {'ok': False, 'error': f'{pet.name} is already checked in.'}, 409

        check_in_time = datetime.now()
        attendance = DaycareAttendance(enrollment_id=enrollment.id, check_in_time=check_in_time)
        db.session.add(attendance)
        db.session.flush()
        attendance_id = attendance.id
        db.session.commit()

        # Auto-assign play group
        try:
            from app.models import PlayGroup
            weight = float(pet.weight) if pet.weight else 0
            size   = 'small' if weight < 25 else ('medium' if weight <= 50 else 'large')
            temp   = pet.temperament or 'calm'
            group  = (PlayGroup.query.filter_by(size_category=size, temperament=temp, active=True).first()
                      or PlayGroup.query.filter_by(size_category=size, temperament='mixed', active=True).first()
                      or PlayGroup.query.filter_by(size_category=size, active=True).first())
            if group:
                DaycareAttendance.query.filter_by(id=attendance_id).update({'play_group_id': group.id})
                db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            from app.audit_service import audit
            audit('daycare.walkin.checkin', 'daycare_attendance', attendance_id, pet.name,
                  f'{pet.name} checked in (regular daycare) at {check_in_time.strftime("%I:%M %p")} by {current_user.first_name} {current_user.last_name}')
        except Exception:
            pass

    else:
        # 'expected' — enrollment saved, no attendance record yet
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('daycare.walkin.expected', 'daycare_enrollment', enrollment.id, pet.name,
                  f'{pet.name} added to expected regular daycare on {visit_date} by {current_user.first_name} {current_user.last_name}')
        except Exception:
            pass

    return {'ok': True}


@bp.route('/daycare/attendance/<int:attendance_id>/checkout', methods=['POST'])
@login_required
@admin_required
def daycare_checkout(attendance_id):
    """Check out a pet"""
    attendance = DaycareAttendance.query.get_or_404(attendance_id)

    # Capture all needed data before commit
    pet         = attendance.enrollment.pet
    owner       = pet.owner
    owner_phone = owner.phone if owner else None
    owner_id    = owner.id if owner else None
    pet_name    = pet.name
    check_out_time = datetime.now()
    time_str    = check_out_time.strftime('%I:%M %p')

    attendance.check_out_time = check_out_time
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('daycare.checkout', 'daycare_attendance', attendance_id, pet_name,
              f'{pet_name} checked out of daycare at {time_str} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{pet_name} checked out at {time_str}.', 'success')

    # Check punch card — issue loyalty credit if threshold reached
    try:
        from app.loyalty_service import check_daycare_punch
        if owner:
            credit = check_daycare_punch(owner, db)
            if credit:
                flash(f'🎉 {owner.first_name} has earned a free daycare day! A loyalty credit of ${float(credit.amount):.2f} has been added to their account.', 'success')
    except ImportError:
        pass  # loyalty_service not deployed
    except Exception as e:
        current_app.logger.error(f'Daycare punch card check failed: {e}')

    # Check daycare milestone — prompt staff to send survey if hit
    if owner_id and owner_phone:
        try:
            from app.survey_service import is_daycare_milestone
            if is_daycare_milestone(owner_id):
                owner_name = owner.first_name + ' ' + owner.last_name if owner else ''
                return redirect(url_for('admin.daycare_dashboard',
                                        survey_prompt=owner_id,
                                        survey_name=owner_name))
        except Exception as e:
            current_app.logger.error(f'Daycare milestone check failed: {e}')

    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/attendance/<int:attendance_id>/waive', methods=['POST'])
@login_required
@admin_required
def daycare_waive_session(attendance_id):
    """Write off a daycare session — removes it from invoices without marking it paid."""
    from app.models import DaycareAttendance
    from datetime import datetime as _dt
    att = DaycareAttendance.query.get_or_404(attendance_id)
    customer_id = att.enrollment.pet.owner.id if att.enrollment and att.enrollment.pet and att.enrollment.pet.owner else None

    att.waived    = True
    att.waived_by = f'{current_user.first_name} {current_user.last_name}'
    att.waived_at = _dt.now()
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('daycare.waive', 'daycare_attendance', attendance_id,
              att.enrollment.pet.name if att.enrollment and att.enrollment.pet else '—',
              f'Session {att.check_in_time.strftime("%b %d, %Y")} written off by {att.waived_by}')
    except Exception:
        pass

    if request.is_json:
        return jsonify({'ok': True})

    if customer_id:
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id, type='daycare'))
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/attendance/<int:attendance_id>/addon', methods=['POST'])
@login_required
@admin_required
def daycare_add_addon(attendance_id):
    """Add or replace add-ons on a checked-in daycare attendance record."""
    att = DaycareAttendance.query.get_or_404(attendance_id)
    from app.rate_resolver import get_rates as _gr
    rates = _gr()
    addon_map = {
        'addon_spa_bath_nails': ('Spa Bath + Nail Trim', rates.get('addon_spa_bath_nails', 30)),
        'addon_spa_bath':       ('Spa Bath',             rates.get('addon_spa_bath', 20)),
        'addon_nail_trim':      ('Nail Trim',             rates.get('addon_nail_trim', 15)),
    }
    selected = []
    for key, (label, price) in addon_map.items():
        if request.form.get(key):
            selected.append(f'{label} (${int(price)})')

    if selected:
        att.addons = 'Add-ons: ' + ', '.join(selected)
    else:
        att.addons = None

    db.session.commit()
    try:
        from app.audit_service import audit
        pet_name = att.enrollment.pet.name if att.enrollment and att.enrollment.pet else '—'
        desc = f'Add-ons set on daycare session: {att.addons or "none"} by {current_user.first_name} {current_user.last_name}'
        audit('daycare.addon', 'daycare_attendance', attendance_id, pet_name, desc)
    except Exception:
        pass

    addon_str = ', '.join(selected) if selected else 'none'
    flash(f'Add-ons updated: {addon_str}.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/enrollment/<int:enrollment_id>/deactivate', methods=['POST'])
@login_required
@admin_required
def deactivate_daycare_enrollment(enrollment_id):
    """Deactivate daycare enrollment"""
    enrollment = DaycareEnrollment.query.get_or_404(enrollment_id)
    enrollment.active = False
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('daycare.unenrolled', 'daycare_enrollment', enrollment_id, enrollment.pet.name,
              f'{enrollment.pet.name} removed from daycare by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{enrollment.pet.name} removed from daycare.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))

@bp.route('/daycare/enrollment/<int:enrollment_id>/toggle-day/<string:day>', methods=['POST'])
@login_required
@admin_required
def toggle_daycare_day(enrollment_id, day):
    """Toggle a single daycare day on or off for an enrollment."""
    enrollment = DaycareEnrollment.query.get_or_404(enrollment_id)

    valid_days = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
    if day not in valid_days:
        flash('Invalid day.', 'danger')
        return redirect(url_for('admin.daycare_dashboard'))

    current_val = getattr(enrollment, day)
    setattr(enrollment, day, not current_val)
    db.session.commit()

    state = 'added' if not current_val else 'removed'
    flash(f'{enrollment.pet.name} — {day.title()} {state}.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/enrollment/<int:enrollment_id>/toggle-special-rate', methods=['POST'])
@login_required
@admin_required
def toggle_special_rate(enrollment_id):
    """Toggle the $20/day special rate for a daycare enrollment."""
    from app.models import DaycareEnrollment
    enrollment = DaycareEnrollment.query.get_or_404(enrollment_id)

    if enrollment.special_rate:
        enrollment.special_rate = None
        flash(f'{enrollment.pet.name} — special rate removed, standard pricing restored.', 'info')
    else:
        enrollment.special_rate = 20.0
        flash(f'{enrollment.pet.name} — special rate applied ($20/day flat).', 'success')

    db.session.commit()
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/schedule')
@login_required
@admin_required
def daycare_schedule():
    """Drag-and-drop daycare schedule board."""
    import json as _json

    pending = DaycareWaitlist.query.order_by(DaycareWaitlist.submitted_date.asc()).all()

    # Active enrollments, grouped by day
    enrollments = (
        DaycareEnrollment.query
        .filter_by(active=True)
        .join(Pet)
        .order_by(Pet.name)
        .all()
    )

    # For each pending entry, resolve the pet_id if a registered user exists
    # so the JS can pass pet_id on drop rather than a string name
    pending_data = []
    for entry in pending:
        pet_id = None
        if entry.user_id:
            matched = Pet.query.filter_by(
                user_id=entry.user_id, name=entry.pet_name, is_active=True
            ).first()
            if matched:
                pet_id = matched.id
        pending_data.append({
            'id':         entry.id,
            'name':       f'{entry.first_name} {entry.last_name}',
            'first_name': entry.first_name,
            'pet_name':   entry.pet_name or '',
            'breed':      entry.breed or '',
            'phone':      entry.phone or '',
            'user_id':    entry.user_id,
            'pet_id':     pet_id,
            'days': {
                'monday':    entry.monday,
                'tuesday':   entry.tuesday,
                'wednesday': entry.wednesday,
                'thursday':  entry.thursday,
                'friday':    entry.friday,
                'saturday':  getattr(entry, 'saturday', False),
                'sunday':    getattr(entry, 'sunday', False),
            },
        })

    # Enrolled pets per day for the board columns
    days = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    board = {day: [] for day in days}
    for enr in enrollments:
        for day in days:
            if getattr(enr, day):
                board[day].append({
                    'enrollment_id': enr.id,
                    'pet_id':        enr.pet.id,
                    'pet_name':      enr.pet.name,
                    'breed':         enr.pet.breed or '',
                    'owner':         f'{enr.pet.owner.first_name} {enr.pet.owner.last_name}',
                })

    return render_template(
        'admin/daycare_schedule.html',
        pending_json  = _json.dumps(pending_data),
        board_json    = _json.dumps(board),
    )


@bp.route('/daycare/schedule/enroll', methods=['POST'])
@login_required
@admin_required
def schedule_enroll():
    """AJAX: add a pet to a day on the schedule board."""
    data      = request.get_json(force=True)
    pet_id    = data.get('pet_id')
    day       = data.get('day')
    days_list = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

    if not pet_id or day not in days_list:
        return jsonify({'ok': False, 'error': 'Invalid pet or day'}), 400

    pet = Pet.query.get(pet_id)
    if not pet:
        return jsonify({'ok': False, 'error': 'Pet not found'}), 404

    enr = DaycareEnrollment.query.filter_by(pet_id=pet_id, active=True).first()
    if enr:
        setattr(enr, day, True)
    else:
        enr = DaycareEnrollment(
            pet_id=pet_id,
            enrollment_date=datetime.now().date(),
            active=True,
            **{d: (d == day) for d in days_list},
        )
        db.session.add(enr)
    db.session.commit()
    return jsonify({'ok': True, 'enrollment_id': enr.id})


@bp.route('/daycare/schedule/unenroll', methods=['POST'])
@login_required
@admin_required
def schedule_unenroll():
    """AJAX: remove a pet from a specific day (deactivate if no days remain)."""
    data      = request.get_json(force=True)
    pet_id    = data.get('pet_id')
    day       = data.get('day')
    days_list = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

    if not pet_id or day not in days_list:
        return jsonify({'ok': False, 'error': 'Invalid pet or day'}), 400

    enr = DaycareEnrollment.query.filter_by(pet_id=pet_id, active=True).first()
    if enr:
        setattr(enr, day, False)
        if not any(getattr(enr, d) for d in days_list):
            enr.active = False
        db.session.commit()
    return jsonify({'ok': True})


@bp.route('/daycare/waitlist/<int:entry_id>/approve-schedule', methods=['POST'])
@login_required
@admin_required
def approve_waitlist_schedule(entry_id):
    """AJAX: approve a waitlist request and enroll the pet for chosen days."""
    data      = request.get_json(force=True)
    pet_id    = data.get('pet_id')
    day_flags = data.get('days', {})   # {monday: true, tuesday: false, …}
    days_list = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

    if not pet_id:
        return jsonify({'ok': False, 'error': 'No pet selected'}), 400
    if not any(day_flags.get(d) for d in days_list):
        return jsonify({'ok': False, 'error': 'Select at least one day'}), 400

    entry = DaycareWaitlist.query.get(entry_id)
    if not entry:
        return jsonify({'ok': False, 'error': 'Waitlist entry not found'}), 404

    pet = Pet.query.get(pet_id)
    if not pet:
        return jsonify({'ok': False, 'error': 'Pet not found'}), 404

    enr = DaycareEnrollment.query.filter_by(pet_id=pet_id, active=True).first()
    if enr:
        for d in days_list:
            if day_flags.get(d):
                setattr(enr, d, True)
    else:
        enr = DaycareEnrollment(
            pet_id=pet_id,
            enrollment_date=datetime.now().date(),
            active=True,
            **{d: bool(day_flags.get(d)) for d in days_list},
        )
        db.session.add(enr)

    db.session.delete(entry)
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('daycare.enrolled', 'daycare_enrollment', enr.id, pet.name,
              f'{pet.name} enrolled via schedule board by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    return jsonify({
        'ok': True,
        'enrollment_id': enr.id,
        'pet_id':    pet.id,
        'pet_name':  pet.name,
        'breed':     pet.breed or '',
        'owner':     f'{pet.owner.first_name} {pet.owner.last_name}',
    })


@bp.route('/daycare/waitlist/<int:entry_id>/contact-schedule', methods=['POST'])
@login_required
@admin_required
def contact_waitlist_schedule(entry_id):
    """AJAX: send SMS to a waitlist entry from the schedule board."""
    data         = request.get_json(force=True)
    message_type = data.get('message_type', 'standby')

    entry      = DaycareWaitlist.query.get_or_404(entry_id)
    phone      = entry.phone
    first_name = entry.first_name
    pet_name   = entry.pet_name or 'your pup'
    business   = current_app.config.get('BUSINESS_NAME', 'Ruff Life Retreat')
    linked_user_id = entry.user_id

    if entry.user_id:
        linked = User.query.get(entry.user_id)
        if linked and linked.phone:
            phone = linked.phone

    if message_type == 'standby':
        body = (
            f"Hi {first_name}! Thank you for your interest in {business} Doggy Daycare. "
            f"We don't have an opening available at this time, but we've placed {pet_name} "
            f"on our standby list and will reach out as soon as a spot opens up! — {business}"
        )
    else:
        body = (
            f"Hi {first_name}! Great news — a spot has opened up in our Doggy Daycare program! "
            f"We'd love to get {pet_name} enrolled. Please reply to this message or give us a call "
            f"to get started. — {business}"
        )

    try:
        from app.sms_service import _normalize_phone
        from app.models import SmsMessage
        from twilio.rest import Client

        to_e164     = _normalize_phone(phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        client      = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                             current_app.config.get('TWILIO_AUTH_TOKEN'))
        message     = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id=linked_user_id, direction='outbound',
            from_number=from_number, to_number=to_e164,
            body=body, twilio_sid=message.sid, is_read=True,
        )
        db.session.add(log)
        entry.contacted = True
        db.session.commit()
        return jsonify({'ok': True})
    except Exception as e:
        current_app.logger.error(f'Schedule board SMS failed for entry {entry_id}: {e}')
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/daycare/waitlist/<int:entry_id>/dismiss', methods=['POST'])
@login_required
@admin_required
def dismiss_waitlist_entry(entry_id):
    """AJAX: remove a waitlist entry without enrolling (decline/dismiss)."""
    entry = DaycareWaitlist.query.get_or_404(entry_id)
    db.session.delete(entry)
    db.session.commit()
    return jsonify({'ok': True})


@bp.route('/daycare/waitlist')
@login_required
@admin_required
def daycare_waitlist_admin():
    """View full daycare waitlist"""
    pending = DaycareWaitlist.query.filter_by(contacted=False).order_by(
        DaycareWaitlist.submitted_date.asc()
    ).all()

    # Build pet lists per entry for the Approve modal — serialised to JSON here
    # so the template never has to deal with escaping
    import json as _json
    entry_pets_map = {}
    for entry in pending:
        if entry.user_id:
            pets_qs = Pet.query.filter_by(user_id=entry.user_id, is_active=True).order_by(Pet.name).all()
        else:
            pets_qs = Pet.query.filter_by(is_active=True).order_by(Pet.name).all()
        entry_pets_map[entry.id] = [{'id': p.id, 'name': p.name} for p in pets_qs]

    # JSON string keyed by string (JSON keys must be strings)
    entry_pets_json = _json.dumps({str(k): v for k, v in entry_pets_map.items()})

    # Days of interest per entry for the Approve modal pre-selection
    entry_days_map = {}
    for entry in pending:
        entry_days_map[str(entry.id)] = {
            'monday':    entry.monday,
            'tuesday':   entry.tuesday,
            'wednesday': entry.wednesday,
            'thursday':  entry.thursday,
            'friday':    entry.friday,
            'saturday':  getattr(entry, 'saturday', False),
            'sunday':    getattr(entry, 'sunday', False),
        }
    entry_days_json = _json.dumps(entry_days_map)

    return render_template('admin/daycare_waitlist.html',
                           pending=pending,
                           entry_pets_json=entry_pets_json,
                           entry_days_json=entry_days_json)


@bp.route('/daycare/waitlist/mark-contacted/<int:entry_id>', methods=['POST'])
@login_required
@admin_required
def mark_waitlist_contacted(entry_id):
    """Toggle contacted status for waitlist entry (legacy — kept for compatibility)"""
    entry = DaycareWaitlist.query.get_or_404(entry_id)
    entry.contacted = not entry.contacted
    db.session.commit()
    status = 'contacted' if entry.contacted else 'not contacted'
    flash(f'{entry.first_name} {entry.last_name} marked as {status}.', 'success')
    return redirect(url_for('admin.daycare_waitlist_admin'))


@bp.route('/daycare/waitlist/<int:entry_id>/approve', methods=['POST'])
@login_required
@admin_required
def approve_waitlist_entry(entry_id):
    """Enroll a pet from the waitlist and remove the waitlist entry."""
    entry     = DaycareWaitlist.query.get_or_404(entry_id)
    pet_id    = request.form.get('pet_id', type=int)
    monday    = bool(request.form.get('monday'))
    tuesday   = bool(request.form.get('tuesday'))
    wednesday = bool(request.form.get('wednesday'))
    thursday  = bool(request.form.get('thursday'))
    friday    = bool(request.form.get('friday'))
    saturday  = bool(request.form.get('saturday'))
    sunday    = bool(request.form.get('sunday'))
    notes     = request.form.get('notes', '')

    if not pet_id or not any([monday, tuesday, wednesday, thursday, friday, saturday, sunday]):
        flash('Please select a pet and at least one day.', 'danger')
        return redirect(url_for('admin.daycare_waitlist_admin'))

    pet = Pet.query.get_or_404(pet_id)
    enrollment = DaycareEnrollment(
        pet_id          = pet_id,
        enrollment_date = datetime.now().date(),
        monday=monday, tuesday=tuesday, wednesday=wednesday,
        thursday=thursday, friday=friday, saturday=saturday, sunday=sunday,
        notes=notes, active=True,
    )
    db.session.add(enrollment)
    db.session.delete(entry)
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('daycare.enrolled', 'daycare_enrollment', enrollment.id, pet.name,
              f'{pet.name} enrolled from waitlist by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    flash(f'{pet.name} enrolled in daycare and removed from the waitlist.', 'success')
    return redirect(url_for('admin.daycare_dashboard'))


@bp.route('/daycare/waitlist/<int:entry_id>/contact', methods=['POST'])
@login_required
@admin_required
def contact_waitlist_entry(entry_id):
    """Send a pre-written SMS to a waitlist customer and mark them as contacted."""
    entry        = DaycareWaitlist.query.get_or_404(entry_id)
    message_type = request.form.get('message_type', 'standby')  # 'standby' or 'opening'

    # Prefer linked user's phone number
    phone = entry.phone
    linked_user_id = entry.user_id
    if entry.user_id:
        linked = User.query.get(entry.user_id)
        if linked and linked.phone:
            phone = linked.phone

    first_name = entry.first_name
    pet_name   = entry.pet_name or 'your pup'
    business   = current_app.config.get('BUSINESS_NAME', 'Ruff Life Retreat')

    if message_type == 'standby':
        body = (
            f"Hi {first_name}! Thank you for your interest in {business} Doggy Daycare. "
            f"We don't have an opening available at this time, but we've placed {pet_name} "
            f"on our standby list and will reach out as soon as a spot opens up! — {business}"
        )
    else:
        body = (
            f"Hi {first_name}! Great news — a spot has opened up in our Doggy Daycare program! "
            f"We'd love to get {pet_name} enrolled. Please reply to this message or give us a call "
            f"to get started. — {business}"
        )

    try:
        from app.sms_service import _normalize_phone
        from app.models import SmsMessage
        from twilio.rest import Client

        to_e164     = _normalize_phone(phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        client      = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                             current_app.config.get('TWILIO_AUTH_TOKEN'))
        message     = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id     = linked_user_id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True,
        )
        db.session.add(log)
        entry.contacted = True
        db.session.commit()
        flash(f'Message sent to {first_name} {entry.last_name}.', 'success')
    except Exception as e:
        current_app.logger.error(f'Waitlist SMS failed for entry {entry_id}: {e}')
        flash(f'SMS failed: {e}', 'danger')

    return redirect(url_for('admin.daycare_waitlist_admin'))

def _parse_hour(time_str, fallback):
    """Parse 'HH:MM' string to integer hour, with fallback."""
    try:
        return int(str(time_str).split(':')[0])
    except (ValueError, TypeError, IndexError):
        return fallback


def get_available_time_slots(target_date, booking_type='check_in'):
    """
    Get available 30-minute time slots for a given date.
    Operating hours are read from FacilitySetting first, with hardcoded fallbacks:
        Mon-Fri  : ops_weekday_open  – ops_weekday_close   (default 07:00–18:00)
        Saturday : ops_saturday_open – ops_saturday_close  (default 07:00–11:00)
        Sunday   : ops_sunday_open   – ops_sunday_close    (default 15:00–18:00)

    Args:
        target_date: Date object to check availability
        booking_type: 'check_in' or 'check_out'

    Returns:
        List of tuples: [(time_string, display_string), ...]
    """
    weekday = target_date.weekday()  # 0=Mon, 5=Sat, 6=Sun

    try:
        from app.settings_service import get_setting as _gs
        wk_open  = _parse_hour(_gs('ops_weekday_open'),   7)
        wk_close = _parse_hour(_gs('ops_weekday_close'),  18)
        sa_open  = _parse_hour(_gs('ops_saturday_open'),  7)
        sa_close = _parse_hour(_gs('ops_saturday_close'), 11)
        su_open  = _parse_hour(_gs('ops_sunday_open'),    15)
        su_close = _parse_hour(_gs('ops_sunday_close'),   18)
    except Exception:
        wk_open, wk_close = 7, 18
        sa_open, sa_close = 7, 11
        su_open, su_close = 15, 18

    if weekday == 6:        # Sunday
        windows = [(su_open, su_close)]
    elif weekday == 5:      # Saturday
        windows = [(sa_open, sa_close)]
    else:                   # Mon-Fri
        windows = [(wk_open, wk_close)]

    all_slots = []
    for (start_h, end_h) in windows:
        hour   = start_h
        minute = 0
        while (hour < end_h) or (hour == end_h and minute == 0):
            time_str = "%02d:%02d" % (hour, minute)
            if hour < 12:
                display = "%d:%02d AM" % (hour, minute)
            elif hour == 12:
                display = "12:%02d PM" % minute
            else:
                display = "%d:%02d PM" % (hour - 12, minute)
            all_slots.append((time_str, display))
            minute += 30
            if minute >= 60:
                minute = 0
                hour  += 1

    # Filter out already-taken slots
    active_bookings = Boarding.query.filter_by(status='active').all()
    available_slots = []

    for time_str, display in all_slots:
        is_available = True
        if booking_type == 'check_in':
            for booking in active_bookings:
                if booking.check_in_date == target_date and booking.check_in_time == time_str:
                    is_available = False
                    break
        elif booking_type == 'check_out':
            for booking in active_bookings:
                if booking.check_out_date == target_date and booking.check_out_time == time_str:
                    is_available = False
                    break
        if is_available:
            available_slots.append((time_str, display))

    return available_slots


@bp.route('/boarding/available-times', methods=['GET'])
@login_required
@admin_required
def get_available_times():
    """AJAX endpoint to get available time slots for a given date"""
    date_str = request.args.get('date')
    booking_type = request.args.get('type', 'check_in')
    
    try:
        target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'error': 'Invalid date format'}), 400
    
    available_slots = get_available_time_slots(target_date, booking_type)
    
    # Return as JSON with time and display name
    slots_data = [{'time': time_str, 'display': display} for time_str, display in available_slots]
    
    return jsonify(slots_data)


@bp.route('/financials')
@login_required
@admin_required
def financials():
    """Financial hub — KPIs, all invoices, all payments, open balances queue."""
    from app.models import Invoice, Payment, Boarding, DaycareAttendance, DaycareEnrollment
    from app.rate_resolver import get_rates, get_pet_boarding_rate
    from datetime import date, datetime as _dt, timedelta

    today       = date.today()
    month_start = today.replace(day=1)
    year_start  = today.replace(month=1, day=1)

    # ── KPI summary — use Payment records as source of truth for revenue.
    # Payment rows exist for every transaction (legacy + new Invoice system);
    # Invoice.paid_at only exists for new-system records, so querying it alone
    # would under-count YTD and this-month totals.
    revenue_month = float(db.session.query(db.func.sum(Payment.amount)).filter(
        Payment.status == 'paid',
        Payment.payment_date >= month_start,
    ).scalar() or 0.0)

    revenue_ytd = float(db.session.query(db.func.sum(Payment.amount)).filter(
        Payment.status == 'paid',
        Payment.payment_date >= year_start,
    ).scalar() or 0.0)

    # outstanding_total is set after queue is built (uses grand_total so it
    # includes legacy unpaid boardings not yet on the Invoice model).

    paid_count_month = Payment.query.filter(
        Payment.status == 'paid',
        Payment.payment_date >= month_start,
    ).count()

    # ── All invoices (newest first) ───────────────────────────────────────
    all_invoices = Invoice.query.order_by(Invoice.created_at.desc()).all()

    # ── All payments (newest first) ───────────────────────────────────────
    all_payments = Payment.query.order_by(Payment.created_at.desc()).all()

    # ── Open balances queue ───────────────────────────────────────────────
    queue = []
    customers_with_pets = User.query.filter_by(role='customer', is_active=True).all()

    for c in customers_with_pets:
        rates           = get_rates(c)
        boarding_lines  = []
        daycare_lines   = []
        boarding_total  = 0.0
        daycare_total   = 0.0
        oldest_date     = None

        for pet in sorted(c.pets, key=lambda p: p.name):
            boardings = Boarding.query.filter_by(
                pet_id=pet.id, status='completed'
            ).order_by(Boarding.check_out_date.asc()).all()

            for b in boardings:
                if b.invoice:
                    if b.invoice.status in ('paid', 'void'):
                        continue
                    line_amt = b.invoice.total
                    boarding_total += line_amt
                    boarding_lines.append({
                        'pet':            pet.name,
                        'dates':          f'{b.check_in_date.strftime("%b %d")} – {b.check_out_date.strftime("%b %d, %Y")}',
                        'detail':         f'Invoice #{b.invoice.invoice_number} · {b.invoice.status.capitalize()}',
                        'amount':         line_amt,
                        'booking_number': b.booking_number or '',
                        'invoice_id':     b.invoice.id,
                        'invoice_status': b.invoice.status,
                    })
                    if oldest_date is None or b.check_out_date < oldest_date:
                        oldest_date = b.check_out_date
                    continue

                if b.payment_id is not None:
                    continue

                days = _boarding_days(b)
                siblings = Boarding.query.filter_by(
                    user_id=c.id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status='completed'
                ).order_by(Boarding.pet_id.asc()).all()
                is_first = (not siblings) or siblings[0].pet_id == pet.id
                rate = get_pet_boarding_rate(pet, c, is_additional=not is_first)
                _, addon_cost = _parse_addons_from_notes(b.special_notes or '', structured_only=True)
                if addon_cost == 0:
                    try:
                        from app.models import Appointment as _Appt, ServiceType as _ST
                        _svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
                        if _svc:
                            _a = _Appt.query.filter_by(
                                pet_id=pet.id, user_id=c.id,
                                service_type_id=_svc.id
                            ).order_by(_Appt.id.desc()).first()
                            if _a and _a.notes:
                                _, addon_cost = _parse_addons_from_notes(_a.notes)
                    except Exception:
                        pass
                line_amt = rate * days + addon_cost
                boarding_total += line_amt
                boarding_lines.append({
                    'pet':            pet.name,
                    'dates':          f'{b.check_in_date.strftime("%b %d")} – {b.check_out_date.strftime("%b %d, %Y")}',
                    'detail':         f'{days} night{"s" if days != 1 else ""} @ ${rate:.0f}' + (f' + ${addon_cost:.0f} add-ons' if addon_cost else ''),
                    'amount':         line_amt,
                    'booking_number': b.booking_number or '',
                    'invoice_id':     None,
                    'invoice_status': None,
                })
                if oldest_date is None or b.check_out_date < oldest_date:
                    oldest_date = b.check_out_date

            for enr in DaycareEnrollment.query.filter_by(pet_id=pet.id).all():
                atts = DaycareAttendance.query.filter_by(
                    enrollment_id=enr.id
                ).filter(
                    DaycareAttendance.check_out_time != None,
                    DaycareAttendance.payment_id == None,
                    DaycareAttendance.waived != True,
                ).order_by(DaycareAttendance.check_in_time.asc()).all()

                for att in atts:
                    week_start = att.check_in_time.date() - timedelta(days=att.check_in_time.weekday())
                    week_end   = week_start + timedelta(days=6)
                    wc = DaycareAttendance.query.filter(
                        DaycareAttendance.enrollment_id == enr.id,
                        DaycareAttendance.check_in_time >= week_start,
                        DaycareAttendance.check_in_time <= week_end
                    ).count()
                    _has_dc_custom2 = enr.special_rate or getattr(pet, 'custom_daycare_rate', None) or getattr(c, 'custom_daycare_rate', None)
                    if _has_dc_custom2:
                        from app.rate_resolver import get_pet_daycare_rate as _gpdr_b
                        rate = _gpdr_b(pet, c, enr)
                    else:
                        rate = rates['daycare'] if wc > 1 else float(current_app.config.get('DAYCARE_RATE_SINGLE', 25.0))
                    _, addon_cost = _parse_addons_from_notes(att.addons or '')
                    line_amt = rate + addon_cost
                    daycare_total += line_amt
                    daycare_lines.append({
                        'pet':    pet.name,
                        'date':   att.check_in_time.strftime('%b %d, %Y'),
                        'detail': f'${rate:.0f}' + (f' + ${addon_cost:.0f} add-ons' if addon_cost else ''),
                        'amount': line_amt,
                    })
                    if oldest_date is None or att.check_in_time.date() < oldest_date:
                        oldest_date = att.check_in_time.date()

        if boarding_total > 0 or daycare_total > 0:
            queue.append({
                'customer':         c,
                'boarding_lines':   boarding_lines,
                'daycare_lines':    daycare_lines,
                'boarding_total':   boarding_total,
                'daycare_total':    daycare_total,
                'total':            boarding_total + daycare_total,
                'days_outstanding': (today - oldest_date).days if oldest_date else 0,
            })

    queue.sort(key=lambda x: x['days_outstanding'], reverse=True)
    grand_total = sum(q['total'] for q in queue)
    # Use queue total as outstanding_total — it includes legacy unpaid boardings
    # that don't yet have Invoice records, so it's more accurate than the
    # Invoice-table-only query.
    outstanding_total = grand_total

    return render_template('admin/financials.html',
        revenue_month=revenue_month,
        revenue_ytd=revenue_ytd,
        outstanding_total=outstanding_total,
        paid_count_month=paid_count_month,
        all_invoices=all_invoices,
        all_payments=all_payments,
        queue=queue,
        grand_total=grand_total,
        today=today,
    )


@bp.route('/invoice-queue')
@login_required
@admin_required
def invoice_queue():
    """Legacy redirect → /financials."""
    from flask import redirect
    return redirect(url_for('admin.financials'))


@bp.route('/checkout-queue-data')
@login_required
@staff_required
def checkout_queue_data():
    """AJAX — today's boarding + daycare checkouts for the slide-out panel."""
    from app.models import DaycareAttendance, DaycareEnrollment, Invoice
    from datetime import date, datetime as _dt

    today      = date.today()
    today_dt_s = _dt.combine(today, _dt.min.time())
    today_dt_e = _dt.combine(today, _dt.max.time())

    items = []

    # ── Boarding checkouts today ────────────────────────────────────────
    boardings = Boarding.query.filter(
        Boarding.check_out_date == today,
        Boarding.status == 'completed',
    ).all()

    from app.models import Pet as _Pet
    for b in boardings:
        pet   = _Pet.query.get(b.pet_id)
        owner = User.query.get(b.user_id)
        if not pet or not owner:
            continue

        if b.invoice:
            inv_status  = b.invoice.status
            if inv_status == 'paid':
                continue  # paid — drop it from the queue
            invoice_url = url_for('admin.view_invoice', inv_id=b.invoice.id)
        else:
            invoice_url = url_for('admin.customer_invoice', customer_id=b.user_id, type='boarding')
            inv_status  = 'legacy'

        checkout_display = ''
        if b.check_out_time:
            try:
                checkout_display = datetime.strptime(str(b.check_out_time)[:5], '%H:%M').strftime('%I:%M %p').lstrip('0')
            except Exception:
                checkout_display = str(b.check_out_time)

        items.append({
            'type':           'boarding',
            'pet_name':       pet.name,
            'owner_name':     f"{owner.first_name} {owner.last_name}",
            'detail':         checkout_display,
            'booking_number': b.booking_number or '',
            'invoice_url':    invoice_url,
            'customer_url':   url_for('admin.customer_detail', customer_id=owner.id),
            'inv_status':     inv_status,
        })

    # ── Daycare checkouts today ─────────────────────────────────────────
    daycare_atts = DaycareAttendance.query.filter(
        DaycareAttendance.check_out_time >= today_dt_s,
        DaycareAttendance.check_out_time <= today_dt_e,
        DaycareAttendance.waived == False,
    ).all()

    for att in daycare_atts:
        enrollment = att.enrollment
        if not enrollment:
            continue
        pet   = _Pet.query.get(enrollment.pet_id)
        owner = User.query.get(pet.user_id) if pet else None
        if not pet or not owner:
            continue

        if att.payment_id:
            continue  # already paid — drop it from the queue

        checkout_display = att.check_out_time.strftime('%I:%M %p').lstrip('0') if att.check_out_time else '1 session'

        items.append({
            'type':           'daycare',
            'pet_name':       pet.name,
            'owner_name':     f"{owner.first_name} {owner.last_name}",
            'detail':         f"Checked out {checkout_display}",
            'booking_number': '',
            'invoice_url':    url_for('admin.customer_invoice', customer_id=owner.id, type='daycare'),
            'customer_url':   url_for('admin.customer_detail', customer_id=owner.id),
            'inv_status':     'unpaid',
        })

    items.sort(key=lambda x: x['owner_name'])

    return jsonify({'count': len(items), 'items': items})


@bp.route('/invoices/audit')
@login_required
@admin_required
def invoice_audit():
    """Invoice register — Open, Paid, Adjustments, SMS History."""
    from app.models import SmsMessage, Payment, Boarding, DaycareAttendance, DaycareEnrollment, InvoiceAdjustment
    from datetime import date, timedelta

    today = date.today()

    # ── TAB 1: Open Invoices ──────────────────────────────────────────────
    # Find every customer with unpaid boarding or daycare
    open_invoices = []
    customers_with_pets = User.query.filter_by(role='customer', is_active=True).all()

    for c in customers_with_pets:
        boarding_balance = 0.0
        daycare_balance  = 0.0
        boarding_count   = 0
        daycare_count    = 0
        oldest_unpaid    = None

        from app.rate_resolver import get_rates
        rates = get_rates(c)

        for pet in c.pets:
            # Unpaid completed boardings
            boardings = Boarding.query.filter_by(
                pet_id=pet.id, status='completed'
            ).filter(Boarding.payment_id == None).all()

            for b in boardings:
                days     = _boarding_days(b)
                siblings = Boarding.query.filter_by(
                    user_id=c.id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status='completed'
                ).order_by(Boarding.pet_id.asc()).all()
                is_first = (not siblings) or siblings[0].pet_id == pet.id
                from app.rate_resolver import get_pet_boarding_rate as _gpbr3
                rate     = _gpbr3(pet, c, is_additional=not is_first)
                _, addon_total = _parse_addons_from_notes(b.special_notes or '', structured_only=True)
                if addon_total == 0:
                    try:
                        from app.models import Appointment as _Ar, ServiceType as _STr
                        _svcr = _STr.query.filter(_STr.name.ilike('%boarding%')).first()
                        if _svcr:
                            _ar = _Ar.query.filter_by(
                                pet_id=pet.id, user_id=c.id,
                                service_type_id=_svcr.id
                            ).order_by(_Ar.id.desc()).first()
                            if _ar and _ar.notes:
                                _, addon_total = _parse_addons_from_notes(_ar.notes)
                    except Exception:
                        pass
                boarding_balance += rate * days + addon_total
                boarding_count   += 1
                if oldest_unpaid is None or b.check_out_date < oldest_unpaid:
                    oldest_unpaid = b.check_out_date

            # Unpaid daycare
            for enr in DaycareEnrollment.query.filter_by(pet_id=pet.id).all():
                atts = DaycareAttendance.query.filter_by(
                    enrollment_id=enr.id
                ).filter(
                    DaycareAttendance.check_out_time != None,
                    DaycareAttendance.payment_id == None,
                    DaycareAttendance.waived != True,
                ).all()
                for att in atts:
                    week_start = att.check_in_time.date() - timedelta(days=att.check_in_time.weekday())
                    week_end   = week_start + timedelta(days=6)
                    wc = DaycareAttendance.query.filter(
                        DaycareAttendance.enrollment_id == enr.id,
                        DaycareAttendance.check_in_time >= week_start,
                        DaycareAttendance.check_in_time <= week_end
                    ).count()
                    # Custom rate (enrollment/pet/customer) takes full priority.
                    # Single-session premium only applies at the facility default level.
                    _has_dc_custom = enr.special_rate or getattr(pet, 'custom_daycare_rate', None) or getattr(c, 'custom_daycare_rate', None)
                    if _has_dc_custom:
                        from app.rate_resolver import get_pet_daycare_rate as _gpdr_a
                        rate = _gpdr_a(pet, c, enr)
                    else:
                        rate = rates['daycare'] if wc > 1 else float(current_app.config.get('DAYCARE_RATE_SINGLE', 25.0))
                    _, _dc_addon = _parse_addons_from_notes(att.addons or '')
                    daycare_balance += rate + _dc_addon
                    daycare_count   += 1

        if boarding_balance > 0 or daycare_balance > 0:
            days_outstanding = (today - oldest_unpaid).days if oldest_unpaid else 0
            open_invoices.append({
                'customer':             c,
                'boarding_balance':     boarding_balance,
                'daycare_balance':      daycare_balance,
                'total_balance':        boarding_balance + daycare_balance,
                'boarding_count':       boarding_count,
                'daycare_count':        daycare_count,
                'days_outstanding':     days_outstanding,
                'has_custom_boarding':  getattr(c, 'custom_boarding_rate', None) is not None,
                'has_custom_daycare':   getattr(c, 'custom_daycare_rate', None) is not None,
                'boarding_rate_eff':    rates['boarding'],
                'daycare_rate_eff':     rates['daycare'],
            })

    open_invoices.sort(key=lambda x: x['total_balance'], reverse=True)
    total_open = sum(i['total_balance'] for i in open_invoices)

    # ── TAB 2: Paid Invoices ──────────────────────────────────────────────
    paid_invoices = (Payment.query
        .filter_by(status='paid')
        .order_by(Payment.payment_date.desc())
        .all())
    total_collected = sum(p.amount for p in paid_invoices)

    # ── TAB 3: Adjustments ───────────────────────────────────────────────
    adjustments = (InvoiceAdjustment.query
        .order_by(InvoiceAdjustment.created_at.desc())
        .all())

    # ── TAB 4: SMS History ────────────────────────────────────────────────
    invoice_msgs = (SmsMessage.query
        .filter(SmsMessage.direction == 'outbound',
                SmsMessage.body.like('%rufflife.app/invoice/%'))
        .order_by(SmsMessage.created_at.desc()).all())

    estimate_msgs = (SmsMessage.query
        .filter(SmsMessage.direction == 'outbound',
                db.or_(SmsMessage.body.like('%rufflife.app/estimate/%'),
                       SmsMessage.body.like('%[checkout-estimate]%')))
        .order_by(SmsMessage.created_at.desc()).all())

    sms_rows = []
    for msg in invoice_msgs:
        sms_rows.append({
            'type': 'Invoice', 'type_color': '#0d6efd',
            'customer': msg.user, 'sent_at': msg.created_at,
            'to_number': msg.to_number, 'body': msg.body, 'auto': False,
        })
    for msg in estimate_msgs:
        is_auto = '[checkout-estimate]' in (msg.body or '')
        sms_rows.append({
            'type': 'Estimate (Auto)' if is_auto else 'Estimate',
            'type_color': '#fd7e14' if is_auto else '#FFC107',
            'customer': msg.user, 'sent_at': msg.created_at,
            'to_number': msg.to_number, 'body': msg.body, 'auto': is_auto,
        })
    sms_rows.sort(key=lambda r: r['sent_at'], reverse=True)

    total_sent       = len(sms_rows)
    invoices_sent    = sum(1 for r in sms_rows if r['type'] == 'Invoice')
    estimates_sent   = sum(1 for r in sms_rows if 'Estimate' in r['type'])
    auto_sent        = sum(1 for r in sms_rows if r['auto'])
    unique_customers = len({r['customer'].id for r in sms_rows if r['customer']})

    return render_template('admin/invoice_audit.html',
        today=today,
        # Tab 1
        open_invoices=open_invoices,
        total_open=total_open,
        # Tab 2
        paid_invoices=paid_invoices,
        total_collected=total_collected,
        # Tab 3
        adjustments=adjustments,
        # Tab 4
        sms_rows=sms_rows,
        total_sent=total_sent,
        invoices_sent=invoices_sent,
        estimates_sent=estimates_sent,
        auto_sent=auto_sent,
        unique_customers=unique_customers,
    )


@bp.route('/boarding/send-checkout-estimates', methods=['POST'])
@login_required
@admin_required
def run_checkout_estimates():
    """Manually trigger checkout day estimate SMS for all pets checking out today."""
    from app.checkout_estimate import run_checkout_estimates as do_run
    try:
        summary = do_run(current_app._get_current_object())
        if summary['sent'] > 0:
            flash(f"Checkout estimates sent — {summary['sent']} SMS sent to today's pickups.", 'success')
        else:
            flash('No checkouts today, or all estimates already sent.', 'info')
    except Exception as e:
        flash(f'Failed: {e}', 'danger')
    return redirect(url_for('admin.boarding_dashboard'))


@bp.route('/boarding/dashboard')
@login_required
@staff_required
def boarding_dashboard():
    """Boarding management dashboard with pending requests, active guests, and calendar."""
    from app.models import Appointment
    import calendar as cal_mod

    today = datetime.now().date()

    # ── Pending boarding appointment requests from customers ──────────────────
    boarding_service = ServiceType.query.filter(
        ServiceType.name.ilike('%boarding%')
    ).first()

    pending_requests = []
    if boarding_service:
        pending_requests = (Appointment.query
            .filter_by(service_type_id=boarding_service.id, status='pending')
            .order_by(Appointment.appointment_date.asc())
            .all())

    # ── Active boarding reservations — split by check-in status ─────────────
    all_active = Boarding.query.filter_by(status='active').order_by(
        Boarding.check_in_date.asc()
    ).all()

    checked_in_bookings = [b for b in all_active if b.checked_in]
    upcoming_bookings   = [b for b in all_active if not b.checked_in]

    # ── Completed bookings (last 30 days) ─────────────────────────────────────
    thirty_days_ago = today - timedelta(days=30)
    completed_bookings = Boarding.query.filter(
        Boarding.status == 'completed',
        Boarding.completed_at >= thirty_days_ago
    ).order_by(Boarding.completed_at.desc()).all()

    # ── Calendar — all active boarding regardless of date ────────────────
    future_bookings = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.check_out_date >= today
    ).all()

    # Build rich calendar data — each date maps to pet names (for highlighting)
    # and detailed booking info (for modal popup)
    boarding_dates  = {}  # date -> [pet names]  (for Jinja calendar)
    calendar_detail = {}  # date -> [{name, owner, checkin, checkout, addons, status}]

    # Pre-fetch boarding service type and related appointments once (not per booking)
    import re
    _boarding_svc = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).first()
    _appt_notes = {}  # (pet_id, user_id) -> notes string
    if _boarding_svc:
        from app.models import Appointment as _Appt
        for _a in _Appt.query.filter_by(service_type_id=_boarding_svc.id).all():
            key = (_a.pet_id, _a.user_id)
            if _a.notes and 'Add-ons:' in _a.notes:
                _appt_notes[key] = _a.notes

    for b in future_bookings:
        # Parse add-ons from pre-fetched appointment notes
        addons = []
        try:
            notes = _appt_notes.get((b.pet_id, b.user_id), '')
            if notes:
                m = re.search(r'Add-ons:\s*(.+)', notes)
                if m:
                    addons = [a.strip() for a in m.group(1).split(',')]
        except Exception:
            pass

        owner = b.pet.owner
        booking_info = {
            'id':        b.id,
            'name':      b.pet.name,
            'breed':     b.pet.breed or 'Dog',
            'owner':     f'{owner.first_name} {owner.last_name}' if owner else '—',
            'phone':     owner.phone or '—' if owner else '—',
            'checkin':   b.check_in_date.isoformat(),
            'checkout':  b.check_out_date.isoformat(),
            'cin_time':  (str(b.check_in_time or '08:00'))[:5],
            'cout_time': (str(b.check_out_time or '17:00'))[:5],
            'kennel':    (f'{(b.kennel_type or "Kennel").title()} #{b.kennel_number}') if b.kennel_number else None,
            'addons':    addons,
            'checked_in': bool(b.checked_in),
        }

        d = b.check_in_date
        while d <= b.check_out_date:
            ds = d.isoformat()
            boarding_dates.setdefault(ds, [])
            boarding_dates[ds].append(b.pet.name)
            calendar_detail.setdefault(ds, [])
            # Tag each entry with what's happening on this specific day
            entry = dict(booking_info)
            entry['is_checkin']  = (d == b.check_in_date)
            entry['is_checkout'] = (d == b.check_out_date)
            calendar_detail[ds].append(entry)
            d += timedelta(days=1)

    # Build 2-month calendar — weeks start Sunday to match Su/Mo/Tu/We/Th/Fr/Sa headers
    # cal_offset allows staff to page forward/back through months
    cal_mod.setfirstweekday(6)  # 6 = Sunday
    cal_offset = request.args.get('cal_offset', 0, type=int)
    # Clamp: don't allow going before current month
    cal_offset = max(0, cal_offset)
    months = []
    for offset in range(2):
        total_offset = cal_offset + offset
        m = (today.month - 1 + total_offset) % 12 + 1
        y = today.year + ((today.month - 1 + total_offset) // 12)
        weeks = cal_mod.monthcalendar(y, m)
        months.append({'year': y, 'month': m,
                       'name': cal_mod.month_name[m], 'weeks': weeks})

    import json
    from app.settings_service import get_kennel_capacity
    kennel_capacity = get_kennel_capacity()
    all_pets = Pet.query.filter_by(is_active=True).order_by(Pet.name).all()
    today_check_in_slots = get_available_time_slots(today, 'check_in')

    return render_template('admin/boarding_dashboard.html',
                         pending_requests=pending_requests,
                         all_bookings=all_active,
                         checked_in_bookings=checked_in_bookings,
                         upcoming_bookings=upcoming_bookings,
                         completed_bookings=completed_bookings,
                         all_pets=all_pets,
                         today=today,
                         today_check_in_slots=today_check_in_slots,
                         months=months,
                         cal_offset=cal_offset,
                         kennel_capacity=kennel_capacity,
                         boarding_dates=json.dumps(boarding_dates),
                         boarding_dates_parsed=boarding_dates,
                         calendar_detail=json.dumps(calendar_detail))


# ============================================================
# OPERATIONS DASHBOARD
# ============================================================

@bp.route('/ops/dashboard')
@login_required
@admin_required
def ops_dashboard():
    """Combined Operations Dashboard: all currently checked-in pets + today's schedule."""
    import json as _json
    from flask import request as _req

    real_today = datetime.now().date()

    # Allow ?date= param to view future dates
    _date_str = _req.args.get('date', '')
    try:
        today = datetime.strptime(_date_str, '%Y-%m-%d').date() if _date_str else real_today
    except ValueError:
        today = real_today
    is_today = (today == real_today)

    # ── Daycare: currently checked in (live — only meaningful for today) ───────
    if is_today:
        _today_att = DaycareAttendance.query.filter(
            DaycareAttendance.check_in_time >= datetime.combine(today, datetime.min.time()),
            DaycareAttendance.check_in_time <= datetime.combine(today, datetime.max.time()),
            DaycareAttendance.check_out_time == None,
        ).all()
    else:
        _today_att = []

    daycare_checked_in = []
    for a in _today_att:
        enr = DaycareEnrollment.query.get(a.enrollment_id)
        if enr and enr.pet:
            daycare_checked_in.append({
                'attendance': a,
                'pet':        enr.pet,
                'owner':      enr.pet.owner,
                'enrollment': enr,
            })

    # ── Boarding: currently checked in (live — only meaningful for today) ──────
    if is_today:
        boarding_checked_in = Boarding.query.filter_by(
            status='active', checked_in=True
        ).order_by(Boarding.check_in_date.asc()).all()
    else:
        # For future dates show pets that will be boarding on that day
        boarding_checked_in = Boarding.query.filter(
            Boarding.status == 'active',
            Boarding.check_in_date <= today,
            Boarding.check_out_date >= today,
        ).order_by(Boarding.check_in_date.asc()).all()

    # ── Daycare expected (works for any date by day-of-week) ──────────────────
    # Recurring enrollments: Mon–Thu only. Walk-ins: Mon–Sat.
    _enr_fields  = {0: 'monday', 1: 'tuesday', 2: 'wednesday', 3: 'thursday', 4: 'friday', 5: 'saturday', 6: 'sunday'}
    _walkin_fields = {0: 'monday', 1: 'tuesday', 2: 'wednesday', 3: 'thursday', 4: 'friday', 5: 'saturday', 6: 'sunday'}
    dow = today.weekday()
    daycare_expected_today = []
    _checked_in_ids = {a.enrollment_id for a in _today_att}
    if dow in _enr_fields:
        field = _enr_fields[dow]
        enrollments = (DaycareEnrollment.query.filter_by(active=True, is_walkin=False)
                       .join(Pet, DaycareEnrollment.pet_id == Pet.id)
                       .order_by(Pet.name).all())
        for e in enrollments:
            if getattr(e, field) and e.id not in _checked_in_ids:
                daycare_expected_today.append(e)
    if dow in _walkin_fields:
        walkin_field = _walkin_fields[dow]
        walkins = (DaycareEnrollment.query.filter_by(active=False, is_walkin=True)
                   .filter(DaycareEnrollment.enrollment_date == today)
                   .join(Pet, DaycareEnrollment.pet_id == Pet.id)
                   .order_by(Pet.name).all())
        for e in walkins:
            # Walk-ins are already scoped to today via enrollment_date; no day-of-week flag needed
            if e.id not in _checked_in_ids:
                daycare_expected_today.append(e)

    # ── Boarding arrivals / departures for selected date ──────────────────────
    boarding_arrivals_today = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.check_in_date == today,
        Boarding.checked_in == False,
    ).all()
    boarding_departures_today = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.check_out_date == today,
    ).all()

    # ── Daycare capacity for selected date (recurring enrollments, Mon–Thu only) ─
    if dow in _enr_fields:
        field = _enr_fields[dow]
        daycare_capacity_today = DaycareEnrollment.query.filter_by(active=True).filter(
            getattr(DaycareEnrollment, field) == True
        ).count()
    else:
        daycare_capacity_today = 0
    DC_MAX = 15

    # ── Ops notes for selected date ───────────────────────────────────────────
    today_notes = OpsNote.query.filter_by(note_date=today).all()
    pet_notes, day_notes = {}, []
    for n in today_notes:
        if n.pet_id:
            pet_notes.setdefault(n.pet_id, []).append(n)
        else:
            day_notes.append(n)

    # ── Actionable alerts ─────────────────────────────────────────────────────

    # 1. Pets checking out today with no invoice sent (payment_id is null)
    uninvoiced_checkouts = Boarding.query.filter(
        Boarding.check_out_date == real_today,
        Boarding.status.in_(['active', 'completed']),
        Boarding.payment_id == None,
    ).order_by(Boarding.check_out_date.asc()).all()

    # 2. Vaccine expirations within 30 days (not already expired)
    from app.models import VaccinationRecord as _VR
    from datetime import timedelta as _td
    _thirty = real_today + _td(days=30)
    vacc_expiring_soon = _VR.query.filter(
        _VR.expiration_date >= real_today,
        _VR.expiration_date <= _thirty,
    ).order_by(_VR.expiration_date.asc()).all()

    # 3. Daycare sessions floating 14+ days unpaid (checked out, not waived, not paid)
    _cutoff = datetime.combine(real_today - _td(days=14), datetime.min.time())
    floating_daycare = DaycareAttendance.query.filter(
        DaycareAttendance.check_out_time != None,
        DaycareAttendance.payment_id == None,
        DaycareAttendance.waived != True,
        DaycareAttendance.check_in_time <= _cutoff,
    ).order_by(DaycareAttendance.check_in_time.asc()).all()

    # 4. Pending boarding approval requests (new + needs re-approval)
    from app.models import Appointment as _Appt, ServiceType as _ST
    _boarding_svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
    pending_approvals = []
    if _boarding_svc:
        pending_approvals = _Appt.query.filter(
            _Appt.service_type_id == _boarding_svc.id,
            db.or_(
                _Appt.status == 'pending',
                db.and_(_Appt.status == 'confirmed', _Appt.needs_reapproval == True),
            )
        ).order_by(_Appt.appointment_date.asc()).all()

    # 5. Pets with no vaccines / missing required vaccines who are here or coming soon:
    #    boarding (active, or scheduled within 7 days), active daycare, appointments within 7 days
    _soon = real_today + _td(days=7)
    _vacc_gap_map = {}  # pet_id -> {'pet': Pet, 'sources': [..]}

    def _gap_add(_pet, _src):
        if not _pet or not _pet.is_active:
            return
        if _pet.vaccination_records and not _pet.missing_required_vaccines:
            return
        _e = _vacc_gap_map.setdefault(_pet.id, {'pet': _pet, 'sources': []})
        if _src not in _e['sources']:
            _e['sources'].append(_src)

    for _b in Boarding.query.filter(
            Boarding.status.in_(['active', 'scheduled']),
            Boarding.check_in_date <= _soon,
            Boarding.check_out_date >= real_today).all():
        _gap_add(_b.pet, 'Boarding' if _b.check_in_date <= real_today
                 else 'Boarding ' + _b.check_in_date.strftime('%b') + ' ' + str(_b.check_in_date.day))
    for _enr in DaycareEnrollment.query.filter_by(active=True).all():
        _gap_add(_enr.pet, 'Daycare')
    for _ap in _Appt.query.filter(
            _Appt.appointment_date >= real_today,
            _Appt.appointment_date <= _soon,
            ~_Appt.status.in_(['cancelled', 'completed', 'denied', 'rejected'])).all():
        _gap_add(_ap.pet, 'Appt ' + _ap.appointment_date.strftime('%b') + ' ' + str(_ap.appointment_date.day))

    vacc_gaps = sorted(_vacc_gap_map.values(),
                       key=lambda e: (bool(e['pet'].vaccination_records), e['pet'].name.lower()))

    # ── All pets (walk-in modal) ──────────────────────────────────────────────
    all_pets = (Pet.query.join(User, Pet.user_id == User.id)
                .filter(User.is_active == True)
                .order_by(Pet.name).all())

    # ── Pending daycare requests ──────────────────────────────────────────────
    pending_requests = (DaycareWaitlist.query
                        .filter_by(contacted=False)
                        .order_by(DaycareWaitlist.submitted_date.asc()).all())
    _req_pets_map, _req_days_map = {}, {}
    for req in pending_requests:
        pets_qs = (Pet.query.filter_by(user_id=req.user_id, is_active=True).order_by(Pet.name).all()
                   if req.user_id else
                   Pet.query.filter_by(is_active=True).order_by(Pet.name).all())
        _req_pets_map[req.id] = [{'id': p.id, 'name': p.name} for p in pets_qs]
        _req_days_map[str(req.id)] = {
            'monday': req.monday, 'tuesday': req.tuesday,
            'wednesday': req.wednesday, 'thursday': req.thursday,
        }
    req_pets_json = _json.dumps({str(k): v for k, v in _req_pets_map.items()})
    req_days_json = _json.dumps(_req_days_map)

    return render_template('admin/ops_dashboard.html',
                           daycare_checked_in=daycare_checked_in,
                           boarding_checked_in=boarding_checked_in,
                           daycare_expected_today=daycare_expected_today,
                           boarding_arrivals_today=boarding_arrivals_today,
                           boarding_departures_today=boarding_departures_today,
                           daycare_capacity_today=daycare_capacity_today,
                           dc_max=DC_MAX,
                           pet_notes=pet_notes,
                           day_notes=day_notes,
                           today=today,
                           real_today=real_today,
                           is_today=is_today,
                           all_pets=all_pets,
                           pending_requests=pending_requests,
                           req_pets_json=req_pets_json,
                           req_days_json=req_days_json,
                           uninvoiced_checkouts=uninvoiced_checkouts,
                           vacc_expiring_soon=vacc_expiring_soon,
                           floating_daycare=floating_daycare,
                           pending_approvals=pending_approvals,
                           vacc_gaps=vacc_gaps)


# ── OpsNote AJAX ─────────────────────────────────────────────────────────────

@bp.route('/ops/note', methods=['POST'])
@login_required
@admin_required
def ops_note_create():
    data      = request.get_json(silent=True) or {}
    note_text = (data.get('note') or '').strip()
    if not note_text:
        return jsonify({'ok': False, 'error': 'Note cannot be empty'}), 400
    from datetime import date as _date
    try:
        note_date = _date.fromisoformat(data.get('note_date') or datetime.now().date().isoformat())
    except ValueError:
        return jsonify({'ok': False, 'error': 'Invalid date'}), 400
    pet_id = data.get('pet_id')
    n = OpsNote(note_date=note_date, pet_id=int(pet_id) if pet_id else None,
                note=note_text, flag_type=data.get('flag_type', 'info'),
                created_by=current_user.id)
    db.session.add(n)
    db.session.commit()
    return jsonify({'ok': True, 'id': n.id, 'note': n.note, 'flag_type': n.flag_type})


@bp.route('/ops/note/<int:note_id>', methods=['DELETE'])
@login_required
@admin_required
def ops_note_delete(note_id):
    n = OpsNote.query.get_or_404(note_id)
    db.session.delete(n)
    db.session.commit()
    return jsonify({'ok': True})


def _check_boarding_conflict(pet_id, check_in_date, check_out_date, exclude_booking_id=None):
    """
    Returns a conflicting Boarding record if the pet already has an active
    reservation that overlaps with the given date range, otherwise None.
    Two stays overlap if one starts before the other ends:
        existing.check_in_date < new.check_out_date
        AND existing.check_out_date > new.check_in_date
    """
    query = Boarding.query.filter(
        Boarding.pet_id == pet_id,
        Boarding.status == 'active',
        Boarding.check_in_date < check_out_date,
        Boarding.check_out_date > check_in_date
    )
    if exclude_booking_id:
        query = query.filter(Boarding.id != exclude_booking_id)
    return query.first()


def _check_customer_vaccinations(user_id):
    """
    Returns a list of (pet_name, reason) tuples for pets that are
    non-compliant — either missing records entirely or all records expired.
    Used to block boarding reservations.
    """
    from app.models import VaccinationRecord
    from datetime import date
    today = date.today()
    owner = User.query.get(user_id)
    if not owner:
        return []
    non_compliant = []
    for pet in owner.pets:
        if not pet.is_active:
            continue
        records = VaccinationRecord.query.filter_by(pet_id=pet.id).all()
        if not records:
            non_compliant.append((pet.name, 'no vaccination records on file'))
        else:
            # Check if ALL records are expired
            valid = [r for r in records if r.expiration_date and r.expiration_date >= today]
            if not valid:
                non_compliant.append((pet.name, 'all vaccination records are expired'))
    return non_compliant


@bp.route('/boarding/create', methods=['POST'])
@login_required
@admin_required
def create_boarding():
    """Create a new boarding reservation"""
    pet_id = request.form.get('pet_id', type=int)
    check_in_date_str = request.form.get('check_in_date')
    check_in_time = request.form.get('check_in_time')
    check_out_date_str = request.form.get('check_out_date')
    check_out_time = request.form.get('check_out_time')
    medications = request.form.get('medications', '')
    feeding_schedule = request.form.get('feeding_schedule', '')
    special_notes = request.form.get('special_notes', '')

    # Build add-on note string
    addon_map = {
        'addon_spa_bath_nails': 'Spa Bath + Nail Trim ($30)',
        'addon_spa_bath':       'Spa Bath ($20)',
        'addon_nail_trim':      'Nail Trim ($15)',
    }
    selected_addons = [label for key, label in addon_map.items() if request.form.get(key)]
    addon_note = ('\nAdd-ons: ' + ', '.join(selected_addons)) if selected_addons else ''

    if not pet_id or not check_in_date_str or not check_in_time or not check_out_date_str or not check_out_time:
        flash('Pet, check-in date/time, and check-out date/time are required.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    try:
        check_in_date  = datetime.strptime(check_in_date_str, '%Y-%m-%d').date()
        check_out_date = datetime.strptime(check_out_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Invalid date format.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    try:
        datetime.strptime(check_in_time, '%H:%M')
        datetime.strptime(check_out_time, '%H:%M')
    except ValueError:
        flash('Invalid time format.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    if check_out_date < check_in_date or (check_out_date == check_in_date and check_out_time <= check_in_time):
        flash('Check-out must be after check-in.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    pet = Pet.query.get_or_404(pet_id)
    user_id = pet.user_id

    # Vaccination check — all active pets on the account must be compliant
    missing_vaccs = _check_customer_vaccinations(user_id)
    if missing_vaccs:
        issues = '; '.join(f'{name} ({reason})' for name, reason in missing_vaccs)
        flash(
            f'Cannot create reservation — the following pet(s) have vaccination issues: '
            f'{issues}. Please upload current vaccination records before booking.',
            'danger'
        )
        return redirect(url_for('admin.boarding_dashboard'))

    # Conflict check
    conflict = _check_boarding_conflict(pet_id, check_in_date, check_out_date)
    if conflict:
        flash(
            f'{pet.name} already has an active boarding reservation from '
            f'{conflict.check_in_date.strftime("%b %d")} to '
            f'{conflict.check_out_date.strftime("%b %d, %Y")}. '
            f'Please adjust the dates or complete the existing reservation first.',
            'danger'
        )
        return redirect(url_for('admin.boarding_dashboard'))

    # Create boarding reservation
    booking = Boarding(
        pet_id=pet_id,
        user_id=user_id,
        check_in_date=check_in_date,
        check_in_time=check_in_time,
        check_out_date=check_out_date,
        check_out_time=check_out_time,
        medications=medications,
        feeding_schedule=feeding_schedule,
        special_notes=(special_notes + addon_note).strip() or '',
        kennel_number=request.form.get('kennel_number', '').strip() or None,
        kennel_type=request.form.get('kennel_type', 'kennel'),
        status='active',
        booking_number=_next_board_number()
    )

    db.session.add(booking)

    # Also create an Appointment record to store add-ons so they appear
    # on estimates, invoices, and the boarding dashboard add-on badges
    if selected_addons:
        try:
            boarding_svc = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).first()
            if boarding_svc:
                from app.models import Appointment
                appt = Appointment(
                    user_id          = user_id,
                    pet_id           = pet_id,
                    service_type_id  = boarding_svc.id,
                    appointment_date = check_in_date,
                    start_time       = datetime.combine(check_in_date, datetime.strptime(check_in_time, '%H:%M').time()),
                    end_time         = datetime.combine(check_out_date, datetime.strptime(check_out_time, '%H:%M').time()),
                    status           = 'confirmed',
                    notes            = 'Add-ons: ' + ', '.join(selected_addons)
                )
                db.session.add(appt)
        except Exception as e:
            current_app.logger.warning(f'Could not create add-on appointment record: {e}')

    db.session.commit()

    addon_msg = f' with {", ".join(selected_addons)}' if selected_addons else ''
    try:
        from app.audit_service import audit
        audit('boarding.created', 'boarding', booking.id,
              f'{pet.name} ({check_in_date} to {check_out_date})',
              f'Boarding reservation created for {pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Boarding reservation created for {pet.name} ({check_in_date} to {check_out_date}){addon_msg}.', 'success')
    return redirect(url_for('admin.boarding_dashboard'))

@bp.route('/boarding/<int:booking_id>/checkin', methods=['POST'])
@login_required
@admin_required
def checkin_boarding(booking_id):
    """Mark a boarding pet as physically checked in."""
    booking = Boarding.query.get_or_404(booking_id)
    booking.checked_in    = True
    booking.checked_in_at = datetime.now()
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('boarding.checkin', 'boarding', booking.id, booking.pet.name,
              f'{booking.pet.name} checked in to boarding by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{booking.pet.name} checked in successfully.', 'success')
    return redirect(url_for('admin.boarding_dashboard'))


@bp.route('/boarding/<int:booking_id>/revert', methods=['POST'])
@login_required
@admin_required
def revert_boarding(booking_id):
    """Revert a completed boarding reservation back to active."""
    booking = Boarding.query.get_or_404(booking_id)

    if booking.status != 'completed':
        flash('Only completed bookings can be reverted.', 'warning')
        return redirect(url_for('admin.boarding_detail', booking_id=booking_id))

    booking.status       = 'active'
    booking.completed_at = None
    booking.checked_in   = True
    db.session.commit()

    # Also revert the linked appointment so it shows correctly on customer portal
    try:
        boarding_service = ServiceType.query.filter(
            ServiceType.name.ilike('%boarding%')
        ).first()
        if boarding_service:
            linked_appt = Appointment.query.filter_by(
                pet_id          = booking.pet_id,
                user_id         = booking.user_id,
                service_type_id = boarding_service.id,
                status          = 'completed',
            ).filter(
                Appointment.appointment_date == booking.check_in_date
            ).first()
            if linked_appt:
                linked_appt.status = 'confirmed'
                db.session.commit()
    except Exception as e:
        current_app.logger.error(f'Failed to revert linked appointment: {e}')

    try:
        from app.audit_service import audit
        audit('boarding.reverted', 'boarding', booking_id, booking.pet.name,
              f'Boarding reverted to active for {booking.pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{booking.pet.name}\'s booking has been reverted to active.', 'success')
    return redirect(url_for('admin.boarding_detail', booking_id=booking_id))


@bp.route('/boarding/<int:booking_id>/complete', methods=['POST'])
@login_required
@admin_required
def complete_boarding(booking_id):
    """Mark a boarding reservation as completed and send satisfaction survey."""
    from app.models import Appointment
    booking = Boarding.query.get_or_404(booking_id)
    booking.status = 'completed'
    booking.completed_at = datetime.now()
    # If the pet is checking out early, move check_out_date to today so
    # billing and records reflect the actual departure date.
    today = datetime.now().date()
    if booking.check_out_date and booking.check_out_date > today:
        booking.check_out_date = today
    db.session.commit()

    # Mark the specific linked appointment as completed (match by check_in_date)
    try:
        boarding_service = ServiceType.query.filter(
            ServiceType.name.ilike('%boarding%')
        ).first()
        if boarding_service:
            linked_appt = Appointment.query.filter_by(
                pet_id          = booking.pet_id,
                user_id         = booking.user_id,
                service_type_id = boarding_service.id,
                status          = 'confirmed',
            ).filter(
                Appointment.appointment_date == booking.check_in_date
            ).first()
            if linked_appt:
                linked_appt.status = 'completed'
                db.session.commit()
    except Exception as e:
        current_app.logger.error(f'Failed to update linked appointment on boarding complete: {e}')

    # Send satisfaction survey only if staff opted in via the checkout modal
    if request.form.get('send_survey') == '1':
        try:
            from app.survey_service import create_and_send_survey
            owner = booking.pet.owner
            if owner:
                sent = create_and_send_survey(owner, 'Boarding', trigger='boarding_complete')
                if sent:
                    flash(f'Survey sent to {owner.first_name} {owner.last_name}.', 'info')
        except Exception as e:
            current_app.logger.error(f'Survey send failed after boarding complete: {e}')

    # Punch card — only active if loyalty_service is deployed
    try:
        from app.loyalty_service import check_boarding_punch
        owner = booking.pet.owner
        if owner:
            credit = check_boarding_punch(owner, db)
            if credit:
                flash(f'🎉 {owner.first_name} has earned a free night! A loyalty credit of ${float(credit.amount):.2f} has been added to their account.', 'success')
    except ImportError:
        pass
    except Exception as e:
        current_app.logger.error(f'Punch card check failed after boarding complete: {e}')

    try:
        from app.audit_service import audit
        audit('boarding.completed', 'boarding', booking.id, booking.pet.name,
              f'Boarding completed for {booking.pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass

    # Last-chance add-on sync: if special_notes has no Add-ons: line, pull from
    # the linked appointment before the invoice snapshot is taken.  This covers
    # the case where (a) staff changed the check-in date during approval and the
    # date-filtered invoice fallback would miss them, or (b) the carry-over at
    # approval silently failed for any reason.
    try:
        if not booking.special_notes or 'Add-ons:' not in (booking.special_notes or ''):
            from app.models import Appointment as _LA, ServiceType as _LST
            import re as _lre
            _lsvc = _LST.query.filter(_LST.name.ilike('%boarding%')).first()
            if _lsvc:
                # Try exact date match first; fall back to most recent for this pet
                _la = (
                    _LA.query.filter_by(
                        pet_id=booking.pet_id, user_id=booking.user_id,
                        service_type_id=_lsvc.id,
                        appointment_date=booking.check_in_date,
                    ).order_by(_LA.id.desc()).first()
                    or
                    _LA.query.filter_by(
                        pet_id=booking.pet_id, user_id=booking.user_id,
                        service_type_id=_lsvc.id,
                    ).order_by(_LA.id.desc()).first()
                )
                if _la and _la.notes and 'Add-ons:' in _la.notes:
                    _lm = _lre.search(r'Add-ons:\s*(.+)', _la.notes)
                    if _lm and _lm.group(1).strip():
                        _base = (booking.special_notes or '').rstrip()
                        booking.special_notes = (
                            (_base + '\nAdd-ons: ' + _lm.group(1).strip()).lstrip('\n')
                        )
                        db.session.flush()
    except Exception as _sync_e:
        current_app.logger.warning(f'Add-on pre-invoice sync failed for boarding {booking_id}: {_sync_e}')

    # Auto-generate snapshot invoice
    try:
        invoice = _generate_boarding_invoice(booking, generated_by_id=current_user.id)
        db.session.commit()
        flash(f'{booking.pet.name}\'s boarding is complete — review the draft invoice below.', 'success')
        return redirect(url_for('admin.view_invoice', inv_id=invoice.id))
    except Exception as _e:
        current_app.logger.error(f'Invoice generation failed for boarding {booking_id}: {_e}')
        flash(f'{booking.pet.name}\'s boarding is complete — invoice is ready to send.', 'success')
        return redirect(url_for('admin.customer_invoice',
                                customer_id=booking.user_id, type='boarding'))

@bp.route('/boarding/<int:booking_id>/cancel', methods=['POST'])
@login_required
@admin_required
def cancel_boarding(booking_id):
    """Cancel a boarding reservation and sync the linked Appointment so the customer portal updates."""
    from app.models import Appointment

    booking = Boarding.query.get_or_404(booking_id)
    booking.status = 'cancelled'

    # Also cancel the linked Appointment so the customer portal updates
    try:
        boarding_svc = ServiceType.query.filter(
            ServiceType.name.ilike('%boarding%')
        ).first()
        if boarding_svc:
            linked_appt = Appointment.query.filter_by(
                pet_id          = booking.pet_id,
                user_id         = booking.user_id,
                service_type_id = boarding_svc.id,
            ).filter(
                Appointment.status.in_(['pending', 'confirmed'])
            ).filter(
                Appointment.appointment_date == booking.check_in_date
            ).first()
            if linked_appt:
                linked_appt.status = 'cancelled'
    except Exception as e:
        current_app.logger.error(f'Failed to cancel linked appointment for boarding {booking_id}: {e}')

    db.session.commit()

    # Notify customer via SMS
    try:
        from app.sms_service import _normalize_phone
        from app.models import SmsMessage
        from twilio.rest import Client
        from app.settings_service import sms_enabled
        owner = booking.pet.owner
        if owner and owner.phone and sms_enabled('sms_boarding_cancellation'):
            to_e164     = _normalize_phone(owner.phone)
            from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
            from app.settings_service import get_business_setting as _gbiz2
            _tpl = _biz_setting('sms_tpl_booking_cancelled')
            body = _tpl.format(
                first_name     = owner.first_name,
                pet_name       = booking.pet.name,
                check_in_date  = booking.check_in_date.strftime('%b %d'),
                check_out_date = booking.check_out_date.strftime('%b %d'),
                business_name  = _gbiz2('business_name', 'Ruff Life Retreat'),
            )
            client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                             current_app.config.get('TWILIO_AUTH_TOKEN'))
            message = client.messages.create(body=body, from_=from_number, to=to_e164)
            log = SmsMessage(
                user_id     = owner.id,
                direction   = 'outbound',
                from_number = from_number,
                to_number   = to_e164,
                body        = body,
                twilio_sid  = message.sid,
                is_read     = True
            )
            db.session.add(log)
            db.session.commit()
    except Exception as e:
        current_app.logger.error(f'Cancel boarding SMS failed for booking {booking_id}: {e}')

    try:
        from app.audit_service import audit
        audit('boarding.cancelled', 'boarding', booking.id, booking.pet.name,
              f'Boarding cancelled for {booking.pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{booking.pet.name}\'s boarding has been cancelled.', 'warning')
    return redirect(url_for('admin.boarding_dashboard'))

@bp.route('/boarding/<int:booking_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_boarding(booking_id):
    """Delete a boarding reservation"""
    booking = Boarding.query.get_or_404(booking_id)
    pet_name = booking.pet.name
    
    db.session.delete(booking)
    db.session.commit()
    
    flash(f'Boarding reservation for {pet_name} has been deleted.', 'info')
    return redirect(url_for('admin.boarding_dashboard'))

@bp.route('/boarding/<int:booking_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def boarding_detail(booking_id):
    """View and edit booking details"""
    import re
    booking = Boarding.query.get_or_404(booking_id)
    
    if request.method == 'POST':
        import re as _re
        booking.medications      = request.form.get('medications', '')
        booking.feeding_schedule = request.form.get('feeding_schedule', '')
        new_notes = request.form.get('special_notes', '')
        # Preserve any existing Add-ons: line — it's managed by the checkboxes, not this textarea
        existing = booking.special_notes or ''
        addon_match = _re.search(r'(?:^|\n)(Add-ons:[^\n]*)', existing)
        if addon_match:
            # Strip any Add-ons: line from what the textarea submitted (safety), then re-append
            new_notes = _re.sub(r'\n?Add-ons:[^\n]*', '', new_notes).rstrip()
            new_notes = (new_notes + '\n' + addon_match.group(1)).lstrip('\n')
        booking.special_notes = new_notes
        db.session.commit()
        flash('Booking details updated.', 'success')
        return redirect(url_for('admin.boarding_dashboard'))

    # Parse add-ons — check special_notes first (staff-added), fall back to appointment notes (legacy).
    # If special_notes contains an explicit "Add-ons:" marker (even empty), staff intentionally set
    # or cleared add-ons via the checkboxes — do NOT fall back to appointment notes in that case.
    addons, _ = _parse_addons_from_notes(booking.special_notes or '', structured_only=True)
    _addons_explicitly_set = booking.special_notes and 'Add-ons:' in booking.special_notes
    if not addons and not _addons_explicitly_set:
        try:
            boarding_svc = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).first()
            if boarding_svc:
                from app.models import Appointment
                # Only look at the appointment for THIS specific stay (matched by check_in_date).
                # Do NOT pull from a different/previous stay's appointment.
                appt = (Appointment.query
                    .filter_by(pet_id=booking.pet_id,
                               service_type_id=boarding_svc.id)
                    .filter(Appointment.appointment_date == booking.check_in_date)
                    .order_by(Appointment.id.desc()).first())
                if appt and appt.notes and 'Add-ons:' in appt.notes:
                    m = re.search(r'Add-ons:\s*(.+)', appt.notes)
                    if m:
                        addons = [a.strip() for a in m.group(1).split(',')]
        except Exception:
            pass

    from datetime import date
    from app.rate_resolver import get_rates, get_pet_boarding_rate

    customer = User.query.get(booking.user_id)
    rates    = get_rates(customer)
    today_d  = date.today()

    # Build invoice preview for active and upcoming boardings
    invoice_preview = None
    if booking.status in ('active', 'upcoming', 'confirmed', 'pending', 'completed'):
        try:
            from app.models import InvoiceAdjustment

            # Nights: base nights + 1 if pickup after 10 AM; minimum 1 for same-day stays.
            # Same-day stays always bill as 1 night — no late-pickup surcharge.
            # Completed boardings use actual checkout time; others use scheduled time.
            _raw = (booking.check_out_date - booking.check_in_date).days
            cout = booking.completed_at.strftime('%H:%M') if booking.completed_at else str(booking.check_out_time or '17:00')[:5]
            days = 1 if _raw == 0 else (_raw if cout <= '10:00' else _raw + 1)

            # Is this the first pet for this stay?
            # Use lowest pet_id among siblings as the primary — same logic as invoice_audit
            all_siblings = Boarding.query.filter(
                Boarding.user_id        == booking.user_id,
                Boarding.check_in_date  == booking.check_in_date,
                Boarding.check_out_date == booking.check_out_date,
                Boarding.status.in_(['active', 'completed'])
            ).order_by(Boarding.pet_id.asc()).all()
            is_first = (not all_siblings) or all_siblings[0].pet_id == booking.pet_id
            # Use full priority chain: pet-level → customer-level → facility default
            nightly  = get_pet_boarding_rate(booking.pet, customer, is_additional=not is_first)
            subtotal = nightly * days

            # Addon lines from appointment notes
            addon_lines = []
            for addon in addons:
                name  = addon.strip()
                price = 0.0
                nl    = name.lower()
                if 'spa bath' in nl and 'nail' in nl:
                    price = rates['addon_spa_bath_nails']
                elif 'spa bath' in nl or 'bath' in nl:
                    price = rates['addon_spa_bath']
                elif 'nail' in nl:
                    price = rates['addon_nail_trim']
                if price > 0:
                    addon_lines.append({'name': name, 'amount': price})

            addon_total = sum(a['amount'] for a in addon_lines)

            # Existing adjustments for this boarding only
            adjustments = InvoiceAdjustment.query.filter(
                InvoiceAdjustment.customer_id == booking.user_id,
                InvoiceAdjustment.adj_type    == 'custom',
                db.or_(
                    InvoiceAdjustment.service_type == 'boarding',
                    InvoiceAdjustment.service_type == None
                )
            ).all()

            invoice_preview = {
                'nights':      days,
                'nightly':     nightly,
                'is_first':    is_first,
                'subtotal':    subtotal,
                'addon_lines': addon_lines,
                'addon_total': addon_total,
                'adjustments': adjustments,
                'grand_total': subtotal + addon_total + sum(a.amount for a in adjustments),
                'has_custom':  rates['has_custom'],
                'rate_note':   rates['note'],
            }
        except Exception as e:
            current_app.logger.error(f'Invoice preview error: {e}')

    import re as _re2
    # Strip the Add-ons: line from the textarea display — it's managed by checkboxes
    special_notes_display = _re2.sub(r'\n?Add-ons:[^\n]*', '', booking.special_notes or '').strip()

    return render_template('admin/boarding_detail.html',
        booking=booking, addons=addons, today=today_d,
        invoice_preview=invoice_preview, rates=rates, customer=customer,
        special_notes_display=special_notes_display)


@bp.route('/boarding/<int:booking_id>/addons', methods=['POST'])
@login_required
@admin_required
def update_boarding_addons(booking_id):
    """AJAX: update the add-ons line in Boarding.special_notes."""
    import re as _re
    booking = Boarding.query.get_or_404(booking_id)
    data = request.get_json(silent=True) or {}
    selected = data.get('addons', [])   # list of keys: 'spa_bath_nails', 'spa_bath', 'nail_trim'

    ADDON_MAP = {
        'spa_bath_nails': 'Spa Bath + Nail Trim ($30)',
        'spa_bath':       'Spa Bath ($20)',
        'nail_trim':      'Nail Trim ($15)',
    }
    # Only accept known keys; build label list
    labels = [ADDON_MAP[k] for k in selected if k in ADDON_MAP]

    # Strip any existing "Add-ons:" line from special_notes, preserving everything else
    notes = booking.special_notes or ''
    notes = _re.sub(r'\n?Add-ons:.*', '', notes).rstrip()

    # Always write the "Add-ons:" line — even when empty.
    # An empty marker ("Add-ons: ") tells the parser add-ons were explicitly cleared
    # and prevents it from falling back to old appointment notes on the next load.
    addon_str = ('Add-ons: ' + ', '.join(labels)) if labels else 'Add-ons: '
    notes = (notes + '\n' + addon_str).lstrip('\n')

    booking.special_notes = notes
    db.session.flush()   # write notes before recalculating

    # ── Sync outstanding payment amount ──────────────────────────────────────
    # If the invoice has already been sent (outstanding Payment exists for this
    # customer), recalculate the full boarding total and update the payment so
    # the amount on record matches what the customer will actually owe.
    try:
        from app.models import Payment as _Payment
        from app.rate_resolver import get_pet_boarding_rate as _gpbr2, get_rates as _gr2
        outstanding = _Payment.query.filter_by(
            customer_id  = booking.user_id,
            service_type = 'Boarding',
            status       = 'outstanding',
        ).first()
        if outstanding:
            _customer = User.query.get(booking.user_id)
            _rates    = _gr2(_customer)
            _new_total = 0.0
            for _pet in _customer.pets:
                for _b in Boarding.query.filter_by(
                    pet_id=_pet.id, status='completed'
                ).filter(Boarding.payment_id == None).all():
                    _days = _boarding_days(_b)
                    _sibs = Boarding.query.filter_by(
                        user_id        = _customer.id,
                        check_in_date  = _b.check_in_date,
                        check_out_date = _b.check_out_date,
                        status         = 'completed',
                    ).order_by(Boarding.pet_id.asc()).all()
                    _is_first = (not _sibs) or _sibs[0].pet_id == _pet.id
                    _rate     = _gpbr2(_pet, _customer, is_additional=not _is_first)
                    _, _addon_cost = _parse_addons_from_notes(_b.special_notes or '', structured_only=True)
                    _new_total += _rate * _days + _addon_cost
            if _new_total > 0:
                outstanding.amount = _new_total
    except Exception as _e:
        current_app.logger.warning(f'Could not sync outstanding payment for boarding {booking_id}: {_e}')

    db.session.commit()

    # ── Audit log ────────────────────────────────────────────────────────────
    try:
        from app.audit_service import audit as _audit
        pet_name  = booking.pet.name if booking.pet else f'pet#{booking.pet_id}'
        addon_str = ', '.join(labels) if labels else 'none'
        _audit(
            'boarding.addons_updated',
            entity_type = 'boarding',
            entity_id   = booking.id,
            entity_name = f'{pet_name} (booking #{booking.id})',
            description = f'Add-ons updated to: {addon_str}',
        )
    except Exception:
        pass

    return {'ok': True, 'addons': labels}


@bp.route('/boarding/<int:booking_id>/update-details', methods=['POST'])
@login_required
@admin_required
def update_booking_details(booking_id):
    """Update booking dates, times, and kennel assignment."""
    booking = Boarding.query.get_or_404(booking_id)

    try:
        check_in_str  = request.form.get('check_in_date', '').strip()
        check_out_str = request.form.get('check_out_date', '').strip()

        if check_in_str:
            booking.check_in_date  = datetime.strptime(check_in_str, '%Y-%m-%d').date()
        if check_out_str:
            booking.check_out_date = datetime.strptime(check_out_str, '%Y-%m-%d').date()

        # Conflict check — exclude this booking itself
        conflict = _check_boarding_conflict(
            booking.pet_id, booking.check_in_date, booking.check_out_date,
            exclude_booking_id=booking.id
        )
        if conflict:
            db.session.rollback()
            flash(
                f'{booking.pet.name} already has an active reservation from '
                f'{conflict.check_in_date.strftime("%b %d")} to '
                f'{conflict.check_out_date.strftime("%b %d, %Y")} that overlaps with these dates.',
                'danger'
            )
            return redirect(url_for('admin.boarding_detail', booking_id=booking_id))

        booking.check_in_time  = request.form.get('check_in_time', booking.check_in_time)
        booking.check_out_time = request.form.get('check_out_time', booking.check_out_time)
        booking.kennel_type    = request.form.get('kennel_type', booking.kennel_type)
        booking.kennel_number  = request.form.get('kennel_number', '').strip() or None

        db.session.commit()
        try:
            from app.audit_service import audit
            audit('boarding.updated', 'boarding', booking_id, booking.pet.name,
                  f'Boarding dates/details updated for {booking.pet.name} by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash('Booking details updated successfully.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to update booking: {e}', 'danger')

    return redirect(url_for('admin.boarding_detail', booking_id=booking_id))

@bp.route('/daycare/waitlist/delete/<int:entry_id>', methods=['POST'])
@login_required
@admin_required
def delete_waitlist_entry(entry_id):
    """Delete a waitlist entry"""
    entry = DaycareWaitlist.query.get_or_404(entry_id)
    name = f'{entry.first_name} {entry.last_name}'
    db.session.delete(entry)
    db.session.commit()
    
    flash(f'Removed {name} from waitlist.', 'success')
    return redirect(url_for('admin.daycare_waitlist_admin'))


# ============================================================
# USER MANAGEMENT
# ============================================================





# ============================================================
# USER MANAGEMENT - Add / Edit / Reset / Toggle / Delete
# ============================================================

@bp.route('/users/add', methods=['GET', 'POST'])
@login_required
@admin_required
def add_user():
    """Add a new user"""
    if request.method == 'POST':
        first_name = request.form.get('first_name', '').strip()
        last_name  = request.form.get('last_name', '').strip()
        email      = request.form.get('email', '').strip().lower()
        password   = request.form.get('password', '').strip()
        role       = request.form.get('role', 'staff')

        if not first_name or not last_name or not email or not password:
            flash('All fields are required.', 'danger')
            return redirect(url_for('admin.users'))

        if User.query.filter_by(email=email).first():
            flash('A user with that email already exists.', 'warning')
            return redirect(url_for('admin.users'))

        user = User(
            first_name=first_name,
            last_name=last_name,
            email=email,
            is_admin=(role == 'admin'),
            role=role,
            is_active=True
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('user.created', 'user', user.id, f'{first_name} {last_name}',
                  f'Staff user {first_name} {last_name} created by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'{first_name} {last_name} created successfully.', 'success')
        return redirect(url_for('admin.users'))

    return redirect(url_for('admin.users'))


@bp.route('/users/<int:user_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_user(user_id):
    """Edit a user's name, email, and role"""
    user = User.query.get_or_404(user_id)

    first_name = request.form.get('first_name', '').strip()
    last_name  = request.form.get('last_name', '').strip()
    email      = request.form.get('email', '').strip().lower()
    role       = request.form.get('role', 'staff')

    if not first_name or not last_name or not email:
        flash('All fields are required.', 'danger')
        return redirect(url_for('admin.users'))

    existing = User.query.filter_by(email=email).first()
    if existing and existing.id != user.id:
        flash('That email is already in use by another user.', 'warning')
        return redirect(url_for('admin.users'))

    user.first_name = first_name
    user.last_name  = last_name
    user.email      = email
    user.is_admin   = (role == 'admin')
    user.role     = role
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('user.updated', 'user', user_id, f'{first_name} {last_name}',
              f'Staff user {first_name} {last_name} updated by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{first_name} {last_name} updated successfully.', 'success')
    return redirect(url_for('admin.users'))


@bp.route('/users/<int:user_id>/reset-password', methods=['POST'])
@login_required
@admin_required
def reset_user_password(user_id):
    """Reset a user password"""
    user     = User.query.get_or_404(user_id)
    password = request.form.get('new_password', '').strip()

    if not password or len(password) < 6:
        flash('Password must be at least 6 characters.', 'danger')
        return redirect(url_for('admin.users'))

    user.set_password(password)
    db.session.commit()
    flash(f'Password for {user.first_name} {user.last_name} has been reset.', 'success')
    return redirect(url_for('admin.users'))


@bp.route('/users/<int:user_id>/toggle-active', methods=['POST'])
@login_required
@admin_required
def toggle_user_active(user_id):
    """Activate or deactivate a user"""
    user = User.query.get_or_404(user_id)

    if user.id == current_user.id:
        flash('You cannot deactivate your own account.', 'warning')
        return redirect(url_for('admin.users'))

    user.is_active = not user.is_active
    db.session.commit()
    status = 'activated' if user.is_active else 'deactivated'
    flash(f'{user.first_name} {user.last_name} has been {status}.', 'success')
    return redirect(url_for('admin.users'))


@bp.route('/users/<int:user_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_user(user_id):
    """Permanently delete a user"""
    user = User.query.get_or_404(user_id)

    if user.id == current_user.id:
        flash('You cannot delete your own account.', 'warning')
        return redirect(url_for('admin.users'))

    name = f'{user.first_name} {user.last_name}'

    # Reassign daily logs authored by this user to the current admin so we
    # don't violate the NOT NULL constraint on daily_log.author_id.
    from app.models import DailyLog
    DailyLog.query.filter_by(author_id=user.id).update({'author_id': current_user.id})
    db.session.flush()

    db.session.delete(user)
    db.session.commit()
    flash(f'{name} has been permanently deleted.', 'danger')
    return redirect(url_for('admin.users'))






@bp.route('/customers/<int:customer_id>')
@login_required
@admin_required
def customer_detail(customer_id):
    from datetime import date
    from app.models import SmsMessage, InvoiceToken, Boarding, ReportCard

    customer = User.query.get_or_404(customer_id)
    today    = date.today()

    # Report cards for all of this customer's pets
    pet_ids      = [p.id for p in customer.pets]
    report_cards = (ReportCard.query
        .filter(ReportCard.pet_id.in_(pet_ids))
        .order_by(ReportCard.card_date.desc())
        .all()) if pet_ids else []

    # Invoice & estimate SMS history for this customer
    invoice_history = (SmsMessage.query
        .filter(
            SmsMessage.user_id   == customer_id,
            SmsMessage.direction == 'outbound',
            db.or_(
                SmsMessage.body.like('%rufflife.app/invoice/%'),
                SmsMessage.body.like('%rufflife.app/estimate/%'),
                SmsMessage.body.like('%[checkout-estimate]%')
            )
        )
        .order_by(SmsMessage.created_at.desc())
        .all())

    # Get token for view links
    token_rec = InvoiceToken.query.filter_by(customer_id=customer_id).first()
    inv_token = token_rec.token if token_rec else None

    # Boarding reservations — all, sorted by check-in desc
    all_boardings = (Boarding.query
        .join(Pet, Boarding.pet_id == Pet.id)
        .filter(Pet.user_id == customer_id)
        .order_by(Boarding.check_in_date.desc())
        .all())

    current_boardings  = [b for b in all_boardings if b.check_in_date <= today <= b.check_out_date and b.status == 'active']
    upcoming_boardings = [b for b in all_boardings if b.check_in_date > today and b.status in ('active', 'pending')]
    past_boardings     = [b for b in all_boardings if b.check_out_date < today or b.status == 'completed']

    from app.rate_resolver import get_rates
    default_rates = get_rates(None)  # facility defaults with no customer override

    return render_template('admin/customer_detail.html',
        customer=customer,
        today=today,
        invoice_history=invoice_history,
        inv_token=inv_token,
        current_boardings=current_boardings,
        upcoming_boardings=upcoming_boardings,
        past_boardings=past_boardings,
        report_cards=report_cards,
        default_rates=default_rates)


@bp.route('/pets/<int:pet_id>/tags', methods=['POST'])
@login_required
@admin_required
def save_pet_tags(pet_id):
    """Save comma-separated tags for a pet — AJAX."""
    import json
    from app.models import Pet as PetModel
    pet  = PetModel.query.get_or_404(pet_id)
    data = request.get_json() or {}
    tags = [t.strip() for t in data.get('tags', []) if t.strip()]
    pet.pet_tags = ','.join(tags) if tags else None
    db.session.commit()
    return json.dumps({'success': True, 'tags': tags}), 200, {'Content-Type': 'application/json'}


@bp.route('/pets/<int:pet_id>/rates', methods=['POST'])
@login_required
@admin_required
def update_pet_rates(pet_id):
    """Save or clear custom pricing rates for a specific pet."""
    from app.models import Pet as PetModel
    pet = PetModel.query.get_or_404(pet_id)
    customer_id = pet.user_id

    if request.form.get('clear_rates'):
        pet.custom_boarding_rate = None
        pet.custom_daycare_rate  = None
        pet.custom_rate_note     = None
        db.session.commit()
        flash(f'Custom rates cleared for {pet.name}.', 'info')
        return redirect(url_for('admin.pet_detail', pet_id=pet_id))

    def parse_rate(field):
        val = request.form.get(field, '').strip()
        if not val:
            return None
        try:
            v = float(val)
            return v if v >= 0 else None
        except (ValueError, TypeError):
            return None

    pet.custom_boarding_rate = parse_rate('custom_boarding_rate')
    pet.custom_daycare_rate  = parse_rate('custom_daycare_rate')
    pet.custom_rate_note     = request.form.get('custom_rate_note', '').strip() or None
    db.session.commit()
    flash(f'Custom rates saved for {pet.name}.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


@bp.route('/customers/<int:customer_id>/rates', methods=['POST'])
@login_required
@admin_required
def update_customer_rates(customer_id):
    """Save or clear custom pricing rates for a customer."""
    customer = User.query.get_or_404(customer_id)

    # Clear all custom rates
    if request.form.get('clear_rates'):
        customer.custom_boarding_rate            = None
        customer.custom_boarding_rate_additional = None
        customer.custom_daycare_rate             = None
        customer.custom_addon_spa_bath_nails     = None
        customer.custom_addon_spa_bath           = None
        customer.custom_addon_nail_trim          = None
        customer.custom_rate_note                = None
        db.session.commit()
        try:
            from app.audit_service import audit
            cname = f'{customer.first_name} {customer.last_name}'
            audit('customer.rates_cleared', 'customer', customer_id, cname,
                  f'Custom rates cleared for {cname} by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash('Custom rates cleared — facility defaults will be used.', 'info')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    def parse_rate(field):
        val = request.form.get(field, '').strip()
        if not val:
            return None
        try:
            v = float(val)
            return v if v >= 0 else None
        except (ValueError, TypeError):
            return None

    customer.custom_boarding_rate            = parse_rate('custom_boarding_rate')
    customer.custom_boarding_rate_additional = parse_rate('custom_boarding_rate_additional')
    customer.custom_daycare_rate             = parse_rate('custom_daycare_rate')
    customer.custom_addon_spa_bath_nails     = parse_rate('custom_addon_spa_bath_nails')
    customer.custom_addon_spa_bath           = parse_rate('custom_addon_spa_bath')
    customer.custom_addon_nail_trim          = parse_rate('custom_addon_nail_trim')
    customer.custom_rate_note                = request.form.get('custom_rate_note', '').strip() or None

    db.session.commit()
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer.rates_updated', 'customer', customer_id, cname,
              f'Custom rates updated for {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Custom rates saved for {customer.first_name} {customer.last_name}.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/pets/<int:pet_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_pet(pet_id):
    from app.models import (Pet, DaycareEnrollment, DaycareAttendance,
                            Boarding, Appointment, ReportCard, VaccinationRecord)
    pet = Pet.query.get_or_404(pet_id)
    name = pet.name
    customer_id = pet.user_id

    try:
        # Delete in dependency order — children before parents
        # Attendance records first (depend on enrollment)
        enrollment_ids = [e.id for e in DaycareEnrollment.query.filter_by(pet_id=pet_id).all()]
        if enrollment_ids:
            DaycareAttendance.query.filter(
                DaycareAttendance.enrollment_id.in_(enrollment_ids)
            ).delete(synchronize_session='fetch')

        DaycareEnrollment.query.filter_by(pet_id=pet_id).delete()
        Boarding.query.filter_by(pet_id=pet_id).delete()
        Appointment.query.filter_by(pet_id=pet_id).delete()
        ReportCard.query.filter_by(pet_id=pet_id).delete()
        VaccinationRecord.query.filter_by(pet_id=pet_id).delete()

        db.session.delete(pet)
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('pet.deleted', 'pet', pet_id, name,
                  f'Pet {name} permanently deleted by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'{name} and all associated records have been deleted.', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Failed to delete pet {pet_id}: {e}')
        flash(f'Failed to delete {name}: {e}', 'danger')

    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/customers')
@login_required
@staff_required
def customers():
    show_archived = request.args.get('show_archived')
    search = request.args.get('q', '').strip()
    sms_filter = request.args.get('sms_filter', '')

    if show_archived:
        query = User.query.filter_by(role='customer', is_active=False)
    else:
        query = User.query.filter_by(role='customer', is_active=True)

    if sms_filter == 'no':
        query = query.filter(
            db.or_(User.sms_opt_in == False, User.sms_opt_in == None)
        )

    if search:
        sl = search.lower()
        all_customers = [c for c in query.order_by(
                             db.func.lower(User.first_name),
                             db.func.lower(User.last_name)
                         ).all()
                         if sl in c.first_name.lower()
                         or sl in c.last_name.lower()
                         or sl in (c.email or '').lower()
                         or sl in (c.phone or '').lower()]
    else:
        all_customers = query.order_by(
            db.func.lower(User.first_name),
            db.func.lower(User.last_name)
        ).all()

    resp = make_response(render_template('admin/customers.html',
        customers=all_customers,
        show_archived=show_archived,
        search=search,
        sms_filter=sms_filter))
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


@bp.route('/customers/create', methods=['POST'])
@login_required
@admin_required
def create_customer():
    """Manually create a customer account from the admin dashboard."""
    first_name             = request.form.get('first_name', '').strip()
    last_name              = request.form.get('last_name', '').strip()
    email                  = request.form.get('email', '').strip().lower()
    phone                  = request.form.get('phone', '').strip() or None
    address                = request.form.get('address', '').strip() or None
    city                   = request.form.get('city', '').strip() or None
    state                  = request.form.get('state', '').strip() or None
    zip_code               = request.form.get('zip_code', '').strip() or None
    emergency_contact_name = request.form.get('emergency_contact_name', '').strip() or None
    emergency_contact_phone= request.form.get('emergency_contact_phone', '').strip() or None
    how_heard              = request.form.get('how_heard', '').strip() or None
    sms_opt_in             = request.form.get('sms_opt_in') == '1'
    password               = request.form.get('password', '').strip()

    if not all([first_name, last_name, email, password]):
        flash('First name, last name, email, and password are required.', 'danger')
        return redirect(url_for('admin.customers'))

    if User.query.filter_by(email=email).first():
        flash(f'An account with email {email} already exists.', 'warning')
        return redirect(url_for('admin.customers'))

    if len(password) < 6:
        flash('Password must be at least 6 characters.', 'danger')
        return redirect(url_for('admin.customers'))

    waiver_collected = request.form.get('waiver_accepted') == '1'

    user = User(
        first_name              = first_name,
        last_name               = last_name,
        email                   = email,
        phone                   = phone,
        address                 = address,
        city                    = city,
        state                   = state,
        zip_code                = zip_code,
        emergency_contact_name  = emergency_contact_name,
        emergency_contact_phone = emergency_contact_phone,
        how_heard               = how_heard,
        sms_opt_in              = sms_opt_in,
        role                    = 'customer',
        is_active               = True,
        onboarding_complete     = True,
        waiver_accepted         = waiver_collected,
        waiver_accepted_at      = datetime.now() if waiver_collected else None,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('customer.created', 'customer', user.id, f'{first_name} {last_name}',
              f'Customer {first_name} {last_name} created by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Customer {first_name} {last_name} created successfully.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=user.id))


@bp.route('/customers/<int:customer_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_customer(customer_id):
    """
    Permanently delete a customer and all their associated data.
    This is irreversible — use archive for soft-delete instead.
    """
    user = User.query.get_or_404(customer_id)

    if user.is_admin:
        flash('Admin accounts cannot be deleted.', 'danger')
        return redirect(url_for('admin.customers'))

    name = f'{user.first_name} {user.last_name}'

    # Delete in dependency order
    try:
        from app.models import (SurveyResponse, SmsMessage, ReportCard,
                                PasswordResetToken, DaycareAttendance,
                                DaycareEnrollment, DaycareWaitlist, Boarding,
                                Appointment, Pet)
        for pet in user.pets:
            ReportCard.query.filter_by(pet_id=pet.id).delete()
            DaycareAttendance.query.filter(
                DaycareAttendance.enrollment_id.in_(
                    db.session.query(DaycareEnrollment.id).filter_by(pet_id=pet.id)
                )
            ).delete(synchronize_session='fetch')
            DaycareEnrollment.query.filter_by(pet_id=pet.id).delete()
            Boarding.query.filter_by(pet_id=pet.id).delete()
            Appointment.query.filter_by(pet_id=pet.id).delete()
            db.session.delete(pet)

        SurveyResponse.query.filter_by(user_id=customer_id).delete()
        SmsMessage.query.filter_by(user_id=customer_id).delete()
        PasswordResetToken.query.filter_by(user_id=customer_id).delete()
        Appointment.query.filter_by(user_id=customer_id).delete()
        DaycareWaitlist.query.filter_by(email=user.email).delete()

        db.session.delete(user)
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('customer.deleted', 'customer', customer_id, name,
                  f'Customer {name} permanently deleted by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Customer {name} and all associated data permanently deleted.', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Failed to delete customer {customer_id}: {e}')
        flash(f'Failed to delete customer: {e}', 'danger')

    return redirect(url_for('admin.customers'))

@bp.route('/customers/<int:customer_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_customer(customer_id):
    """Edit a customer's contact and personal information."""
    customer = User.query.get_or_404(customer_id)

    customer.first_name              = request.form.get('first_name', '').strip()
    customer.last_name               = request.form.get('last_name', '').strip()
    customer.email                   = request.form.get('email', '').strip()
    customer.phone                   = request.form.get('phone', '').strip() or None
    customer.address                 = request.form.get('address', '').strip() or None
    customer.city                    = request.form.get('city', '').strip() or None
    customer.state                   = request.form.get('state', '').strip() or None
    customer.zip_code                = request.form.get('zip_code', '').strip() or None
    customer.emergency_contact_name  = request.form.get('emergency_contact_name', '').strip() or None
    customer.emergency_contact_phone = request.form.get('emergency_contact_phone', '').strip() or None
    customer.sms_opt_in              = request.form.get('sms_opt_in') == '1'
    customer.is_active               = request.form.get('is_active') == '1'

    new_password     = request.form.get('new_password', '').strip()
    confirm_password = request.form.get('confirm_password', '').strip()
    if new_password:
        if new_password != confirm_password:
            flash('Passwords do not match — other changes were saved.', 'warning')
        elif len(new_password) < 8:
            flash('Password must be at least 8 characters — other changes were saved.', 'warning')
        else:
            customer.set_password(new_password)

    db.session.commit()
    try:
        from app.audit_service import audit
        audit('customer.edited', 'customer', customer_id,
              f'{customer.first_name} {customer.last_name}',
              f'Customer profile edited by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{customer.first_name} {customer.last_name} updated successfully.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/photos/upload', methods=['POST'])
@login_required
@admin_required
def upload_customer_photo(customer_id):
    """Upload a photo to a customer's gallery."""
    from app.models import CustomerPhoto
    from werkzeug.utils import secure_filename

    customer = User.query.get_or_404(customer_id)
    photo    = request.files.get('photo')
    caption  = request.form.get('caption', '').strip() or None

    if not photo or not photo.filename:
        flash('No photo selected.', 'warning')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    upload_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'customers', str(customer_id))
    os.makedirs(upload_dir, exist_ok=True)

    from datetime import datetime as dt
    timestamp = dt.now().strftime('%Y%m%d%H%M%S')
    filename  = secure_filename(f'{timestamp}_{photo.filename}')
    photo.save(os.path.join(upload_dir, filename))

    rec = CustomerPhoto(
        user_id     = customer_id,
        filename    = filename,
        caption     = caption,
        uploaded_by = current_user.id
    )
    db.session.add(rec)
    db.session.commit()
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer_photo.uploaded', 'customer', customer_id, cname,
              f'Photo uploaded for {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash('Photo uploaded successfully.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


# ============================================================
# PAYMENT TRACKING
# ============================================================
# ============================================================
# PAYMENT TRACKING
# ============================================================

@bp.route('/payments/outstanding')
@login_required
@admin_required
def outstanding_balances():
    """Report of all customers with outstanding balances."""
    from app.models import Payment
    from datetime import date, timedelta

    today = date.today()

    # Get all outstanding payments grouped by customer
    outstanding = (Payment.query
        .filter_by(status='outstanding')
        .order_by(Payment.payment_date.asc())
        .all())

    # Group by customer
    customer_map = {}
    for p in outstanding:
        cid = p.customer_id
        if cid not in customer_map:
            customer_map[cid] = {
                'customer': p.customer,
                'payments': [],
                'total': 0,
                'oldest_date': p.payment_date,
            }
        customer_map[cid]['payments'].append(p)
        customer_map[cid]['total'] += p.amount
        if p.payment_date < customer_map[cid]['oldest_date']:
            customer_map[cid]['oldest_date'] = p.payment_date

    # Sort by oldest outstanding date descending (most overdue first)
    rows = sorted(customer_map.values(),
                  key=lambda x: x['oldest_date'])

    # Summary stats
    total_outstanding = sum(r['total'] for r in rows)
    over_30 = [r for r in rows if (today - r['oldest_date']).days > 30]
    over_60 = [r for r in rows if (today - r['oldest_date']).days > 60]

    return render_template('admin/outstanding_balances.html',
                           rows=rows,
                           total_outstanding=total_outstanding,
                           over_30=over_30,
                           over_60=over_60,
                           today=today)


@bp.route('/payments')
@login_required
@admin_required
def payments():
    """All payments across all customers"""
    from app.models import Payment
    all_payments = Payment.query.order_by(Payment.payment_date.desc()).all()
    customers = User.query.filter_by(role='customer').order_by(User.last_name).all()
    total_paid = sum(p.amount for p in all_payments if p.status == 'paid')
    total_outstanding = sum(p.amount for p in all_payments if p.status == 'outstanding')
    return render_template('admin/payments.html',
        payments=all_payments,
        customers=customers,
        total_paid=total_paid,
        total_outstanding=total_outstanding)


@bp.route('/payments/add', methods=['POST'])
@login_required
@admin_required
def add_payment():
    """Add a new payment"""
    from app.models import Payment
    from datetime import date
    customer_id    = request.form.get('customer_id')
    amount         = request.form.get('amount')
    payment_date   = request.form.get('payment_date')
    service_type   = request.form.get('service_type', '').strip()
    payment_method = request.form.get('payment_method', '').strip()
    notes          = request.form.get('notes', '').strip()
    status         = request.form.get('status', 'paid')

    if not customer_id or not amount or not payment_date:
        flash('Customer, amount, and date are required.', 'danger')
        return redirect(request.referrer or url_for('admin.payments'))

    payment = Payment(
        customer_id=int(customer_id),
        amount=float(amount),
        payment_date=date.fromisoformat(payment_date),
        service_type=service_type,
        payment_method=payment_method,
        notes=notes,
        status=status
    )
    db.session.add(payment)
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('payment.created', 'payment', payment.id,
              f'Customer #{customer_id}',
              f'Payment of ${amount} recorded by {current_user.first_name} {current_user.last_name}',
              {'method': payment_method, 'status': status})
    except Exception: pass
    flash('Payment recorded successfully.', 'success')
    return redirect(request.referrer or url_for('admin.payments'))


@bp.route('/payments/<int:payment_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_payment(payment_id):
    """Edit a payment"""
    from app.models import Payment
    from datetime import date
    payment = Payment.query.get_or_404(payment_id)
    payment.amount         = float(request.form.get('amount', payment.amount))
    payment.payment_date   = date.fromisoformat(request.form.get('payment_date'))
    payment.service_type   = request.form.get('service_type', '').strip()
    payment.payment_method = request.form.get('payment_method', '').strip()
    payment.notes          = request.form.get('notes', '').strip()
    payment.status         = request.form.get('status', 'paid')
    db.session.commit()
    flash('Payment updated.', 'success')
    return redirect(request.referrer or url_for('admin.payments'))


@bp.route('/payments/<int:payment_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_payment(payment_id):
    """Delete a payment"""
    from app.models import Payment
    payment = Payment.query.get_or_404(payment_id)
    db.session.delete(payment)
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('payment.deleted', 'payment', payment_id, f'Payment #{payment_id}',
              f'Payment #{payment_id} deleted by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash('Payment deleted.', 'danger')
    return redirect(request.referrer or url_for('admin.payments'))


def _next_board_number():
    """
    Generate the next sequential BOARD-N number.
    Scans existing booking_number values to find the highest N, then returns N+1.
    Safe against gaps or manually edited numbers.
    """
    rows = db.session.execute(
        db.text("SELECT booking_number FROM boarding WHERE booking_number IS NOT NULL")
    ).fetchall()
    max_n = 0
    for row in rows:
        try:
            n = int(str(row[0]).split('-')[1])
            if n > max_n:
                max_n = n
        except (IndexError, ValueError, AttributeError):
            pass
    return f'BOARD-{max_n + 1}'


def _boarding_days(b):
    """
    Calculate billable nights for a boarding record.
    Base = checkout_date - checkin_date (nights slept), minimum 1 for same-day stays.
    If pickup is after 10:00 AM, the checkout day counts as an extra night.
    e.g. Jun 20–22, pickup at 5 PM = 3 nights; pickup at 9 AM = 2 nights.
    Same-day (day boarding): always bills as 1 night.

    For completed boardings, uses the actual checkout time (completed_at) so the
    invoice reflects when the customer actually picked up, not the scheduled time.
    For active/upcoming boardings, falls back to the scheduled check_out_time.
    """
    raw = (b.check_out_date - b.check_in_date).days
    if raw == 0:
        return 1  # same-day stay always bills as 1 night, no late-pickup surcharge
    # Use actual pickup time if available, otherwise scheduled time
    if b.completed_at:
        cout = b.completed_at.strftime('%H:%M')
    else:
        cout = str(b.check_out_time or '17:00')[:5]
    return raw if cout <= '10:00' else raw + 1


@bp.route('/customers/<int:customer_id>/invoice')
@login_required
@admin_required
def customer_invoice(customer_id):
    """Printable invoice — boarding or daycare, controlled by ?type= param."""
    from app.models import Payment, Boarding, DaycareAttendance, DaycareEnrollment, InvoiceAdjustment
    from datetime import date, timedelta
    import re

    customer     = User.query.get_or_404(customer_id)
    today        = date.today()
    invoice_type = request.args.get('type', 'boarding')  # 'boarding' or 'daycare'
    payment_id   = request.args.get('payment_id', type=int)  # view a specific paid invoice

    # If viewing a specific payment, load it for display
    viewing_payment = None
    if payment_id:
        viewing_payment = Payment.query.filter_by(id=payment_id, customer_id=customer_id).first()

    # Resolve customer-specific or facility-default rates
    from app.rate_resolver import get_rates, get_pet_boarding_rate, get_pet_daycare_rate
    rates = get_rates(customer)

    DAYCARE_SINGLE = float(current_app.config.get('DAYCARE_RATE_SINGLE', 25.0))

    def daycare_rate_for_attendance(attendance, pet=None):
        enrollment = attendance.enrollment
        from app.rate_resolver import get_pet_daycare_rate as _gdr
        return _gdr(pet, customer, enrollment)

    open_mode    = request.args.get('open') == '1'
    pet_sections = []

    for pet in sorted(customer.pets, key=lambda p: p.name):
        lines = []

        if invoice_type == 'boarding':
            if viewing_payment:
                # Show boardings paid under this specific payment
                boardings = Boarding.query.filter_by(
                    pet_id=pet.id, payment_id=payment_id
                ).order_by(Boarding.check_in_date.asc()).all()
            elif open_mode:
                # Show active (currently checked-in) boardings — estimated invoice
                boardings = Boarding.query.filter_by(
                    pet_id=pet.id, status='active'
                ).order_by(Boarding.check_in_date.asc()).all()
            else:
                # Boarding records — completed and unpaid
                boardings = Boarding.query.filter_by(
                    pet_id=pet.id, status='completed'
                ).filter(Boarding.payment_id == None).order_by(
                    Boarding.check_in_date.asc()
                ).all()

            for b in boardings:
                days     = _boarding_days(b)
                sibling_status = 'active' if open_mode else 'completed'
                siblings = Boarding.query.filter_by(
                    user_id=b.user_id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status=sibling_status
                ).order_by(Boarding.pet_id.asc()).all()
                is_first   = (not siblings) or siblings[0].pet_id == pet.id
                rate       = get_pet_boarding_rate(pet, customer, is_additional=not is_first)
                amount     = rate * days

                # Detect custom rate source
                _b_pet_custom  = getattr(pet, 'custom_boarding_rate', None) is not None
                _b_cust_custom = getattr(customer, 'custom_boarding_rate', None) is not None or (
                    not is_first and getattr(customer, 'custom_boarding_rate_additional', None) is not None
                )
                _b_is_custom   = _b_pet_custom or _b_cust_custom
                _b_rate_label  = f'${rate:.2f}'.rstrip('0').rstrip('.')

                addons = []
                try:
                    # structured_only=True prevents care notes ("please trim nails",
                    # "give a bath") from being misread as billable add-ons.
                    addons, _at = _parse_addons_from_notes(
                        b.special_notes or '', structured_only=True
                    )
                    if not addons:
                        # Older bookings stored add-ons only in the appointment notes.
                        # Date-gate: only read notes from an appointment whose date
                        # matches THIS boarding's check-in date — prevents old add-ons
                        # from a previous stay carrying over to a new invoice.
                        from app.models import Appointment as _Appt, ServiceType as _ST
                        _svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
                        if _svc:
                            _a = _Appt.query.filter_by(
                                pet_id=pet.id, user_id=customer.id,
                                service_type_id=_svc.id,
                                appointment_date=b.check_in_date,
                            ).order_by(_Appt.id.desc()).first()
                            if _a and _a.notes:
                                addons, _ = _parse_addons_from_notes(_a.notes)
                except Exception:
                    pass

                lines.append({
                    'type':            'boarding',
                    'boarding_id':     b.id,
                    'paid_payment_id': b.payment_id,  # None = unpaid; set = already paid
                    'line_key':        f'boarding_{b.id}',
                    'description':     f'Boarding — {b.check_in_date.strftime("%b %d")} to {b.check_out_date.strftime("%b %d, %Y")}',
                    'detail':          ' · '.join(filter(None, [
                        f'{days} night{"s" if days != 1 else ""} @ {_b_rate_label}/night',
                        'custom rate' if _b_is_custom else '',
                        'additional pet' if not is_first else '',
                    ])),
                    'amount':          amount,
                    'addons':          addons,
                    'addon_total':     sum(_parse_addon_price(a) for a in addons),
                })

        elif invoice_type == 'daycare':
            enrollments = DaycareEnrollment.query.filter_by(pet_id=pet.id).all()
            for enr in enrollments:
                if viewing_payment:
                    # Show daycare sessions paid under this specific payment
                    attendances = DaycareAttendance.query.filter_by(
                        enrollment_id=enr.id, payment_id=payment_id
                    ).order_by(DaycareAttendance.check_in_time.asc()).all()
                else:
                    # Daycare attendance — checked out, not written off, and either:
                    # (a) unpaid (payment_id=None), or
                    # (b) pre-stamped to an outstanding invoice sent via SMS
                    _dc_outstanding = Payment.query.filter_by(
                        customer_id  = customer_id,
                        service_type = 'Daycare',
                        status       = 'outstanding'
                    ).first()
                    _dc_out_id = _dc_outstanding.id if _dc_outstanding else None
                    _att_q = DaycareAttendance.query.filter_by(
                        enrollment_id=enr.id
                    ).filter(
                        DaycareAttendance.check_out_time != None,
                        DaycareAttendance.waived != True,
                    )
                    if _dc_out_id:
                        _att_q = _att_q.filter(db.or_(
                            DaycareAttendance.payment_id == None,
                            DaycareAttendance.payment_id == _dc_out_id,
                        ))
                    else:
                        _att_q = _att_q.filter(DaycareAttendance.payment_id == None)
                    attendances = _att_q.order_by(DaycareAttendance.check_in_time.asc()).all()

                for att in attendances:
                    rate = daycare_rate_for_attendance(att)
                    _dc_pet_custom  = getattr(pet, 'custom_daycare_rate', None) is not None
                    _dc_cust_custom = getattr(customer, 'custom_daycare_rate', None) is not None
                    _dc_is_custom   = _dc_pet_custom or _dc_cust_custom
                    _dc_rate_label  = f'${rate:.2f}'.rstrip('0').rstrip('.')
                    _dc_detail      = _dc_rate_label + '/day'
                    if _dc_is_custom:
                        _dc_detail += ' · custom rate'
                    lines.append({
                        'type':          'daycare',
                        'attendance_id': att.id,
                        'line_key':      f'daycare_{att.id}',
                        'description':   f'Daycare — {att.check_in_time.strftime("%b %d, %Y")}',
                        'detail':        _dc_detail,
                        'amount':        rate,
                        'addons':        [],
                        'addon_total':   0,
                    })

        if lines:
            subtotal = sum(l['amount'] + l['addon_total'] for l in lines)
            pet_sections.append({'pet': pet, 'lines': lines, 'subtotal': subtotal})

    # ── Invoice adjustments scoped to this invoice type ───────────────────
    all_adjs    = InvoiceAdjustment.query.filter_by(customer_id=customer_id).all()
    type_prefix = invoice_type  # 'boarding' or 'daycare'

    # Filter by service_type column if set, fall back to line_key prefix for legacy records
    def adj_matches_type(a):
        if a.service_type:
            return a.service_type == invoice_type
        if a.line_key:
            return a.line_key.startswith(type_prefix)
        return invoice_type == 'boarding'  # legacy untyped adjustments default to boarding

    adj_by_key   = {a.line_key: a for a in all_adjs
                    if a.adj_type == 'override' and a.line_key and adj_matches_type(a)}
    custom_lines = [a for a in all_adjs
                    if a.adj_type == 'custom' and adj_matches_type(a)]

    # Apply overrides
    for section in pet_sections:
        for line in section['lines']:
            key = line.get('line_key')
            if key and key in adj_by_key:
                line['override']       = adj_by_key[key]
                line['display_amount'] = adj_by_key[key].amount
            else:
                line['override']       = None
                # display_amount = nightly cost only; add-ons are shown as
                # separate sub-rows so the line detail and the amount agree.
                line['display_amount'] = line['amount']
        # subtotal = nightly charges + add-on totals (+ any overrides already absorbed)
        section['subtotal'] = sum(
            l['display_amount'] + (l['addon_total'] if not l['override'] else 0)
            for l in section['lines']
        )

    # ── Payment history ───────────────────────────────────────────────────
    if open_mode:
        # Open boarding estimate — don't load past payment history; it's not relevant
        # and would incorrectly offset the projected balance.
        payments   = []
        total_paid = 0.0
    elif viewing_payment and viewing_payment.status == 'paid':
        # Paid receipt view — everything shown on this page was paid under this
        # payment. Set total_paid = total_outstanding so balance always shows $0.
        # (Multiple invoices can be tied to a single Payment record with a lower
        # amount if send_invoice reused the record; we trust the Invoice status.)
        payments          = [viewing_payment]
        total_paid        = 0.0  # overwritten after total_outstanding is known
        _paid_receipt     = True
    else:
        payments   = Payment.query.filter_by(
            customer_id=customer_id,
            service_type=invoice_type.capitalize()
        ).order_by(Payment.payment_date.desc()).all()

        # Only credit payments that are directly linked to the boardings shown on
        # THIS invoice. Summing all historical paid payments would incorrectly
        # apply prior-stay payments against the current unpaid invoice.
        invoice_payment_ids = {
            line['paid_payment_id']
            for section in pet_sections
            for line in section['lines']
            if line.get('paid_payment_id') is not None
        }
        total_paid = sum(
            p.amount for p in payments
            if p.status == 'paid' and p.id in invoice_payment_ids
        )
    adj_total         = sum(a.amount for a in custom_lines)
    total_outstanding = sum(s['subtotal'] for s in pet_sections) + adj_total
    grand_total       = total_outstanding

    # Paid receipt — now that we know the total, set total_paid to match so
    # balance shows $0.  (total_paid was held at 0.0 in the branch above.)
    if locals().get('_paid_receipt'):
        total_paid = total_outstanding

    return render_template('admin/invoice.html',
        customer=customer,
        invoice_type=invoice_type,
        pet_sections=pet_sections,
        custom_lines=custom_lines,
        payments=payments,
        total_paid=total_paid,
        total_outstanding=total_outstanding,
        true_balance=max(0.0, total_outstanding - total_paid),
        grand_total=grand_total,
        today=today,
        rates=rates,
        viewing_payment=viewing_payment,
        open_mode=open_mode)



def _parse_addons_from_notes(notes, structured_only=False):
    """
    Parse add-ons from notes.
    structured_only=True  → only honour the 'Add-ons:' prefix (safe for
                            special_notes which may contain care instructions).
    structured_only=False → also applies a freetext keyword fallback, kept for
                            legacy appointment notes from before the Add-ons prefix.
    """
    import re as _re
    if not notes:
        return [], 0.0
    addons = []
    total  = 0.0
    # Structured (always checked first)
    if 'Add-ons:' in notes:
        m = _re.search(r'Add-ons:\s*(.+)', notes)
        if m:
            for item in m.group(1).split(','):
                item = item.strip()
                if not item:
                    continue
                addons.append(item)
                pm = _re.search(r'\$(\d+)', item)
                if pm:
                    total += float(pm.group(1))
        return addons, total
    if structured_only:
        return [], 0.0
    # Freetext fallback — only for legacy appointment notes
    n = notes.lower()
    has_bath  = any(w in n for w in ['bath', 'bathe', 'wash', 'shampoo', 'spa'])
    has_nails = any(w in n for w in ['nail', 'nails', 'trim', 'clip'])
    if has_bath and has_nails:
        addons.append('Spa Bath + Nail Trim ($30)'); total = 30.0
    elif has_bath:
        addons.append('Spa Bath ($20)');  total = 20.0
    elif has_nails:
        addons.append('Nail Trim ($15)'); total = 15.0
    return addons, total

def _parse_addon_price(addon_str):
    """Extract dollar amount from addon string like 'Spa Bath ($20)'."""
    import re
    m = re.search(r'\$(\d+)', addon_str)
    return float(m.group(1)) if m else 0.0



@bp.route('/customers/<int:customer_id>/estimate/send-sms', methods=['POST'])
@login_required
@admin_required
def send_estimate_sms(customer_id):
    """Generate a tokenized estimate link and send it to the customer via SMS."""
    from app.models import InvoiceToken, SmsMessage, Boarding, DaycareAttendance, DaycareEnrollment
    from app.sms_service import _normalize_phone
    import secrets, re
    from datetime import date, timedelta

    customer = User.query.get_or_404(customer_id)

    if not customer.phone:
        flash('No phone number on file — SMS not sent.', 'danger')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id))

    # Reuse or create token (same token as invoice — different URL path)
    token_rec = InvoiceToken.query.filter_by(customer_id=customer_id).first()
    if not token_rec:
        token_rec = InvoiceToken(
            customer_id = customer_id,
            token       = secrets.token_urlsafe(32)
        )
        db.session.add(token_rec)

    token_rec.last_sent = datetime.now()
    db.session.commit()

    # Calculate estimate total from active boardings + open daycare sessions
    from app.rate_resolver import get_rates as _get_rates
    _rates         = _get_rates(customer)
    DAYCARE_MULTI  = _rates['daycare']
    DAYCARE_SINGLE = float(current_app.config.get('DAYCARE_RATE_SINGLE', 25.0))

    def _boarding_days(b):
        base = (b.check_out_date - b.check_in_date).days
        if base == 0:
            return 1
        cout = b.completed_at.strftime('%H:%M') if b.completed_at else str(b.check_out_time or '17:00')[:5]
        return base if cout <= '10:00' else base + 1

    total = 0.0
    pet_lines = []

    for pet in customer.pets:
        pet_total = 0.0

        # Active boardings (not yet completed)
        boardings = Boarding.query.filter(
            Boarding.pet_id == pet.id,
            Boarding.status == 'active'
        ).all()

        for b in boardings:
            days = _boarding_days(b)
            siblings = Boarding.query.filter_by(
                user_id=b.user_id,
                check_in_date=b.check_in_date,
                check_out_date=b.check_out_date,
            ).filter(Boarding.status == 'active').order_by(Boarding.pet_id.asc()).all()
            is_first = (not siblings) or siblings[0].pet_id == pet.id
            from app.rate_resolver import get_pet_boarding_rate as _gpbr
            rate   = _gpbr(pet, customer, is_additional=not is_first)
            amount = rate * days
            addon_names = []
            try:
                _addons, addon_cost = _parse_addons_from_notes(b.special_notes or '', structured_only=True)
                if not _addons:
                    # Legacy fallback: add-ons stored only in appointment notes
                    from app.models import Appointment as _ApptE, ServiceType as _STE
                    _svc_e = _STE.query.filter(_STE.name.ilike('%boarding%')).first()
                    if _svc_e:
                        _appt_e = _ApptE.query.filter_by(
                            pet_id=pet.id, user_id=customer.id,
                            service_type_id=_svc_e.id,
                            appointment_date=b.check_in_date,
                        ).order_by(_ApptE.id.desc()).first()
                        if _appt_e and _appt_e.notes:
                            _addons, addon_cost = _parse_addons_from_notes(_appt_e.notes)
                amount += addon_cost
                addon_names = [a.split('(')[0].strip() for a in _addons]
            except Exception:
                pass

            pet_total += amount

            # Include add-on names in the line for the SMS
            if addon_names:
                pet_lines.append(f'{pet.name}: ${pet_total:.2f} (incl. {", ".join(addon_names)})')
            else:
                pet_lines.append(f'{pet.name}: ${pet_total:.2f}')

        total += pet_total

    if total <= 0:
        flash('No active services found to estimate.', 'warning')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id))

    try:
        from twilio.rest import Client
        from app.settings_service import sms_enabled, get_business_setting
        if not sms_enabled('sms_estimate'):
            flash(f'Estimate recorded — SMS is currently disabled.', 'info')
            return redirect(url_for('admin.customer_invoice', customer_id=customer_id))
        to_e164     = _normalize_phone(customer.phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        business    = get_business_setting('business_name', 'Ruff Life Retreat')
        domain      = get_business_setting('business_domain', 'rufflife.app')
        link        = f'https://{domain}/estimate/{token_rec.token}'

        pet_summary = ', '.join(pet_lines)
        _tpl = _biz_setting('sms_tpl_estimate')
        body = _tpl.format(
            first_name    = customer.first_name,
            business_name = business,
            total         = f'{total:.2f}',
            pet_summary   = pet_summary,
            link          = link,
        )

        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                         current_app.config.get('TWILIO_AUTH_TOKEN'))
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(log)
        db.session.commit()
        flash(f'Estimate sent to {customer.first_name} — ${total:.2f}.', 'success')

    except Exception as e:
        current_app.logger.error(f'Estimate SMS failed for customer {customer_id}: {e}')
        flash(f'Failed to send SMS: {e}', 'danger')

    return redirect(url_for('admin.customer_invoice', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/invoice/adjustment/override', methods=['POST'])
@login_required
@admin_required
def invoice_override_line(customer_id):
    """Override the amount on a specific auto-calculated invoice line."""
    from app.models import InvoiceAdjustment
    line_key    = request.form.get('line_key', '').strip()
    description = request.form.get('description', '').strip()
    try:
        amount = float(request.form.get('amount', 0))
    except ValueError:
        flash('Invalid amount.', 'danger')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id))

    if not line_key:
        flash('Missing line reference.', 'danger')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id))

    # Update existing override or create new one
    adj = InvoiceAdjustment.query.filter_by(
        customer_id=customer_id, adj_type='override', line_key=line_key
    ).first()

    if adj:
        adj.amount      = amount
        adj.description = description
    else:
        adj = InvoiceAdjustment(
            customer_id = customer_id,
            adj_type    = 'override',
            line_key    = line_key,
            description = description,
            amount      = amount,
            created_by  = current_user.id
        )
        db.session.add(adj)

    db.session.commit()
    flash(f'Line amount updated to ${amount:.2f}.', 'success')
    return redirect(url_for('admin.customer_invoice', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/invoice/adjustment/override/<int:adj_id>/delete', methods=['POST'])
@login_required
@admin_required
def invoice_override_delete(customer_id, adj_id):
    """Remove a line override, restoring the calculated amount."""
    from app.models import InvoiceAdjustment
    adj = InvoiceAdjustment.query.get_or_404(adj_id)
    db.session.delete(adj)
    db.session.commit()
    flash('Override removed — calculated amount restored.', 'info')
    return redirect(url_for('admin.customer_invoice', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/invoice/adjustment/custom', methods=['POST'])
@login_required
@admin_required
def invoice_add_custom_line(customer_id):
    """Add a custom line item (charge or discount) to an invoice."""
    from app.models import InvoiceAdjustment

    # Accept either 'label' or 'description' field name
    description = (request.form.get('label') or request.form.get('description') or '').strip()
    adj_type    = request.form.get('adjustment_type', 'custom')
    service_type = request.form.get('invoice_type', 'boarding')  # 'boarding' or 'daycare'

    try:
        amount = float(request.form.get('amount', 0))
    except ValueError:
        flash('Invalid amount.', 'danger')
        return redirect(request.referrer or url_for('admin.customer_invoice', customer_id=customer_id))

    if not description:
        flash('Description is required.', 'danger')
        return redirect(request.referrer or url_for('admin.customer_invoice', customer_id=customer_id))

    # Make discounts negative automatically if type is 'discount' and amount is positive
    if adj_type == 'discount' and amount > 0:
        amount = -amount

    adj = InvoiceAdjustment(
        customer_id  = customer_id,
        adj_type     = 'custom',
        description  = description,
        amount       = amount,
        service_type = service_type,
        created_by   = current_user.id
    )
    db.session.add(adj)
    db.session.commit()
    label = 'Discount' if amount < 0 else 'Charge'
    flash(f'{label} of ${abs(amount):.2f} added to invoice.', 'success')
    return redirect(request.referrer or url_for('admin.customer_invoice', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/invoice/adjustment/custom/<int:adj_id>/delete', methods=['POST'])
@login_required
@admin_required
def invoice_delete_custom_line(customer_id, adj_id):
    """Remove a custom line item from an invoice."""
    from app.models import InvoiceAdjustment
    adj = InvoiceAdjustment.query.get_or_404(adj_id)
    db.session.delete(adj)
    db.session.commit()
    flash('Line item removed.', 'info')
    return redirect(url_for('admin.customer_invoice', customer_id=customer_id))


@bp.route('/customers/<int:customer_id>/invoice/send-sms', methods=['POST'])
@login_required
@admin_required
def send_invoice_sms(customer_id):
    """Generate a tokenized invoice link, send it via SMS, and create an outstanding Payment record."""
    from app.models import InvoiceToken, SmsMessage, Payment, Boarding, DaycareAttendance, DaycareEnrollment, InvoiceAdjustment
    from app.sms_service import _normalize_phone
    from app.rate_resolver import get_rates
    from datetime import date, timedelta
    import secrets

    customer     = User.query.get_or_404(customer_id)
    invoice_type = request.form.get('invoice_type', 'boarding')

    if not customer.phone:
        flash('No phone number on file — SMS not sent.', 'danger')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id, type=invoice_type))

    # ── Calculate invoice total ───────────────────────────────────────────
    rates = get_rates(customer)
    today = date.today()
    total = 0.0
    _sms_attendance_ids = []   # daycare session IDs included in this invoice

    for pet in customer.pets:
        if invoice_type == 'boarding':
            boardings = Boarding.query.filter_by(
                pet_id=pet.id, status='completed'
            ).filter(Boarding.payment_id == None).all()
            for b in boardings:
                # Skip boardings already tracked by the new Invoice model —
                # those are invoiced via the Invoice system, not legacy payments.
                try:
                    if b.invoice:
                        continue
                except Exception:
                    pass
                days     = _boarding_days(b)
                siblings = Boarding.query.filter_by(
                    user_id=customer.id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status='completed'
                ).order_by(Boarding.pet_id.asc()).all()
                is_first = (not siblings) or siblings[0].pet_id == pet.id
                from app.rate_resolver import get_pet_boarding_rate as _gpbr4
                rate     = _gpbr4(pet, customer, is_additional=not is_first)
                _, addon_cost = _parse_addons_from_notes(b.special_notes or '', structured_only=True)
                total += rate * days + addon_cost
        else:
            for enr in DaycareEnrollment.query.filter_by(pet_id=pet.id).all():
                atts = DaycareAttendance.query.filter_by(
                    enrollment_id=enr.id
                ).filter(
                    DaycareAttendance.check_out_time != None,
                    DaycareAttendance.payment_id == None,
                    DaycareAttendance.waived != True,
                ).all()
                for att in atts:
                    week_start = att.check_in_time.date() - timedelta(days=att.check_in_time.weekday())
                    week_end   = week_start + timedelta(days=6)
                    wc = DaycareAttendance.query.filter(
                        DaycareAttendance.enrollment_id == enr.id,
                        DaycareAttendance.check_in_time >= week_start,
                        DaycareAttendance.check_in_time <= week_end
                    ).count()
                    rate = enr.special_rate if enr.special_rate else (
                        rates['daycare'] if wc > 1
                        else float(current_app.config.get('DAYCARE_RATE_SINGLE', 25.0))
                    )
                    _, _sms_addon = _parse_addons_from_notes(att.addons or '')
                    total += rate + _sms_addon
                    _sms_attendance_ids.append(att.id)

    # Apply custom line adjustments
    adjs = InvoiceAdjustment.query.filter_by(
        customer_id=customer_id, adj_type='custom'
    ).filter(
        db.or_(InvoiceAdjustment.service_type == invoice_type,
               InvoiceAdjustment.service_type == None)
    ).all()
    total += sum(a.amount for a in adjs)
    total  = max(0.0, total)

    # ── Reuse or create token ─────────────────────────────────────────────
    token_rec = InvoiceToken.query.filter_by(customer_id=customer_id).first()
    if not token_rec:
        token_rec = InvoiceToken(
            customer_id = customer_id,
            token       = secrets.token_urlsafe(32)
        )
        db.session.add(token_rec)

    token_rec.last_sent = datetime.now()
    db.session.flush()

    # ── Auto-create outstanding Payment record ────────────────────────────
    if total > 0:
        # Check if an outstanding payment already exists for this type to avoid duplicates
        existing = Payment.query.filter_by(
            customer_id  = customer_id,
            service_type = invoice_type.capitalize(),
            status       = 'outstanding'
        ).first()

        if existing:
            # Update existing outstanding payment amount
            existing.amount       = total
            existing.payment_date = today
            existing.notes        = f'{invoice_type.capitalize()} invoice sent via SMS — updated'
            sms_payment = existing
        else:
            sms_payment = Payment(
                customer_id    = customer_id,
                amount         = total,
                payment_date   = today,
                service_type   = invoice_type.capitalize(),
                payment_method = 'Invoice',
                status         = 'outstanding',
                notes          = f'{invoice_type.capitalize()} invoice sent via SMS'
            )
            db.session.add(sms_payment)

        # Stamp daycare sessions so they don't reappear on future invoices.
        # mark_invoice_paid will re-stamp them with the final paid payment ID.
        if invoice_type == 'daycare' and _sms_attendance_ids:
            db.session.flush()  # ensure sms_payment.id is assigned
            for aid in _sms_attendance_ids:
                att = DaycareAttendance.query.get(aid)
                if att:
                    att.payment_id = sms_payment.id

    db.session.commit()

    # ── Send SMS ──────────────────────────────────────────────────────────
    try:
        from twilio.rest import Client
        from app.settings_service import sms_enabled as _sms_ok, get_business_setting as _biz
        if not _sms_ok('sms_invoice'):
            flash(f'{invoice_type.capitalize()} invoice recorded — SMS is currently disabled.', 'info')
            return redirect(url_for('admin.customer_detail', customer_id=customer_id))
        to_e164     = _normalize_phone(customer.phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        business    = _biz('business_name', 'Ruff Life Retreat')
        domain      = _biz('business_domain', 'rufflife.app')
        link        = f'https://{domain}/invoice/{token_rec.token}'

        _tpl = _biz_setting('sms_tpl_invoice')
        body = _tpl.format(
            first_name    = customer.first_name,
            invoice_type  = invoice_type,
            business_name = business,
            total         = f'{total:.2f}',
            link          = link,
        )

        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                         current_app.config.get('TWILIO_AUTH_TOKEN'))
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(log)
        db.session.commit()
        try:
            from app.audit_service import audit
            audit('invoice.sent', 'customer', customer_id,
                  f'{customer.first_name} {customer.last_name}',
                  f'{invoice_type.capitalize()} invoice ${total:.2f} sent via SMS by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Invoice sent to {customer.first_name} via SMS — ${total:.2f} recorded as outstanding.', 'success')

    except Exception as e:
        current_app.logger.error(f'Invoice SMS failed for customer {customer_id}: {e}')
        flash(f'Failed to send SMS: {e}', 'danger')

    return redirect(url_for('admin.customer_invoice', customer_id=customer_id, type=invoice_type))


@bp.route('/customers/<int:customer_id>/invoice/pay', methods=['POST'])
@login_required
@admin_required
def mark_invoice_paid(customer_id):
    """Mark unpaid service records as paid, scoped to boarding or daycare."""
    from app.models import Payment, Boarding, DaycareAttendance, DaycareEnrollment
    from datetime import date, timedelta
    import re

    customer     = User.query.get_or_404(customer_id)
    today        = date.today()
    method       = request.form.get('payment_method', 'card')
    invoice_type = request.form.get('invoice_type', 'boarding')

    DAYCARE_MULTI  = 20.00
    DAYCARE_SINGLE = 25.00

    total          = 0.0
    boarding_ids   = []
    attendance_ids = []

    for pet in customer.pets:
        if invoice_type == 'boarding':
            boardings = Boarding.query.filter_by(
                pet_id=pet.id, status='completed'
            ).filter(Boarding.payment_id == None).all()

            for b in boardings:
                days     = _boarding_days(b)
                siblings = Boarding.query.filter_by(
                    user_id=b.user_id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status='completed'
                ).order_by(Boarding.pet_id.asc()).all()
                is_first = (not siblings) or siblings[0].pet_id == pet.id
                rate     = 40.00 if is_first else 25.00
                amount   = rate * days

                try:
                    from app.models import Appointment as _Appt, ServiceType as _ST
                    _svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
                    if _svc:
                        _a = _Appt.query.filter_by(
                            pet_id=pet.id, user_id=customer.id,
                            service_type_id=_svc.id
                        ).order_by(_Appt.id.desc()).first()
                        if _a and _a.notes:
                            _, addon_cost = _parse_addons_from_notes(_a.notes)
                            amount += addon_cost
                except Exception:
                    pass

                total += amount
                boarding_ids.append(b.id)

        elif invoice_type == 'daycare':
            # Find any outstanding daycare payment that was pre-stamped by send_invoice_sms
            outstanding_pay = Payment.query.filter_by(
                customer_id  = customer_id,
                service_type = 'Daycare',
                status       = 'outstanding'
            ).first()
            outstanding_id = outstanding_pay.id if outstanding_pay else None

            for enr in DaycareEnrollment.query.filter_by(pet_id=pet.id).all():
                # Include sessions that are either unstamped (payment_id=None)
                # or pre-stamped to the outstanding invoice (sent via SMS but not yet paid).
                q = DaycareAttendance.query.filter_by(
                    enrollment_id=enr.id
                ).filter(
                    DaycareAttendance.check_out_time != None,
                    DaycareAttendance.waived != True,
                )
                if outstanding_id:
                    q = q.filter(db.or_(
                        DaycareAttendance.payment_id == None,
                        DaycareAttendance.payment_id == outstanding_id,
                    ))
                else:
                    q = q.filter(DaycareAttendance.payment_id == None)
                attendances = q.all()
                for att in attendances:
                    week_start = att.check_in_time.date() - timedelta(days=att.check_in_time.weekday())
                    week_end   = week_start + timedelta(days=6)
                    week_count = DaycareAttendance.query.filter(
                        DaycareAttendance.enrollment_id == enr.id,
                        DaycareAttendance.check_in_time >= week_start,
                        DaycareAttendance.check_in_time <= week_end
                    ).count()
                    rate = enr.special_rate if enr.special_rate else (DAYCARE_MULTI if week_count > 1 else DAYCARE_SINGLE)
                    _, addon_cost = _parse_addons_from_notes(att.addons or '')
                    total += rate + addon_cost
                    attendance_ids.append(att.id)

    if total <= 0:
        flash('No unpaid services found.', 'info')
        return redirect(url_for('admin.customer_invoice', customer_id=customer_id, type=invoice_type))

    # Add Zelle processing fee
    ZELLE_FEE = 3.00
    zelle_fee_applied = method.lower() == 'zelle'
    if zelle_fee_applied:
        total += ZELLE_FEE

    records_count = len(boarding_ids) or len(attendance_ids)
    notes_str = f'{invoice_type.capitalize()} invoice paid — {records_count} record(s)'
    if zelle_fee_applied:
        notes_str += f' + $3.00 Zelle fee'

    payment = Payment(
        customer_id    = customer_id,
        amount         = round(total, 2),
        payment_date   = today,
        payment_method = method,
        service_type   = invoice_type.capitalize(),
        notes          = notes_str,
        status         = 'paid'
    )
    db.session.add(payment)
    db.session.flush()

    for bid in boarding_ids:
        b = Boarding.query.get(bid)
        if b:
            b.payment_id = payment.id

    for aid in attendance_ids:
        a = DaycareAttendance.query.get(aid)
        if a:
            a.payment_id = payment.id

    db.session.commit()
    try:
        from app.audit_service import audit
        audit('invoice.paid', 'payment', payment.id,
              f'Customer #{customer_id}',
              f'{invoice_type.capitalize()} invoice ${total:.2f} paid — recorded by {current_user.first_name} {current_user.last_name}')
    except Exception: pass

    # Send payment receipt SMS to customer
    try:
        from app.sms_service import _send as _sms
        from app.settings_service import sms_enabled as _sms_ok, get_business_setting as _biz
        if _sms_ok('sms_payment_receipt'):
            _biz_name   = _biz('business_name', 'Ruff Life Retreat')
            _biz_phone  = _biz('business_phone', '(912) 648-2295')
            _biz_domain = _biz('business_domain', 'rufflife.app')
            _tpl = _biz_setting('sms_tpl_payment_receipt')
            _receipt_body = _tpl.format(
                first_name     = customer.first_name,
                invoice_type   = invoice_type,
                total          = f'{total:.2f}',
                business_name  = _biz_name,
                business_phone = _biz_phone,
                business_domain = _biz_domain,
            )
            _sms(customer.phone, _receipt_body, user_id=customer.id)
    except Exception as _sms_err:
        current_app.logger.error(f'Receipt SMS failed for customer {customer_id}: {_sms_err}')

    flash(f'{invoice_type.capitalize()} invoice marked as paid — ${total:.2f} recorded. Receipt SMS sent.', 'success')
    if request.form.get('_next_queue'):
        return redirect(url_for('admin.invoice_queue'))
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/reports')
@login_required
@admin_required
def reports_dashboard():
    """Analytics and reporting dashboard."""
    from app.models import Payment, Boarding, DaycareAttendance, DaycareEnrollment, VaccinationRecord
    from datetime import date, timedelta
    from collections import defaultdict
    import json, re

    today     = date.today()
    year      = today.year

    # ── 1. Monthly Revenue (last 12 months) ───────────────────────────────
    revenue_months  = []
    revenue_boarding = []
    revenue_daycare  = []
    revenue_addons   = []

    DAYCARE_MULTI  = 20.0
    DAYCARE_SINGLE = 25.0

    def _boarding_days_r(b):
        base = (b.check_out_date - b.check_in_date).days
        if base == 0:
            return 1
        cout = b.completed_at.strftime('%H:%M') if b.completed_at else str(b.check_out_time or '17:00')[:5]
        return base if cout <= '10:00' else base + 1

    for i in range(11, -1, -1):
        mo = (today.month - 1 - i) % 12 + 1
        yr = today.year - ((i - today.month + 1) // 12 + (1 if (i - today.month + 1) % 12 != 0 else 0))
        if mo > today.month:
            yr = today.year - 1
        # Recalculate properly
        from datetime import date as d_
        ref = d_(today.year, today.month, 1)
        for _ in range(i):
            ref = (ref.replace(day=1) - timedelta(days=1)).replace(day=1)
        mo, yr = ref.month, ref.year

        revenue_months.append(ref.strftime('%b %Y'))

        # Boarding revenue from payments in that month
        mo_payments = Payment.query.filter(
            Payment.status == 'paid',
            db.extract('month', Payment.payment_date) == mo,
            db.extract('year',  Payment.payment_date) == yr
        ).all()

        b_rev  = sum(p.amount for p in mo_payments
                     if p.service_type and 'board' in p.service_type.lower())
        dc_rev = sum(p.amount for p in mo_payments
                     if p.service_type and 'daycare' in p.service_type.lower())
        # Everything else counts as add-ons/misc
        other  = sum(p.amount for p in mo_payments
                     if p.service_type and 'board' not in p.service_type.lower()
                     and 'daycare' not in p.service_type.lower())

        revenue_boarding.append(round(b_rev + other * 0.5, 2))
        revenue_daycare.append(round(dc_rev, 2))
        revenue_addons.append(round(other * 0.5, 2))

    # ── 2. Outstanding Balances (top 10 customers) ────────────────────────
    outstanding_raw = (db.session.query(
        Payment.customer_id,
        db.func.sum(Payment.amount).label('total')
    ).filter_by(status='outstanding')
     .group_by(Payment.customer_id)
     .order_by(db.func.sum(Payment.amount).desc())
     .limit(10).all())

    outstanding_labels  = []
    outstanding_amounts = []
    for row in outstanding_raw:
        c = User.query.get(row.customer_id)
        if c:
            outstanding_labels.append(f'{c.first_name} {c.last_name}')
            outstanding_amounts.append(float(row.total))

    # ── 3. Add-on Attach Rate ─────────────────────────────────────────────
    from app.models import Appointment, ServiceType as _ST
    _bsvc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
    total_boarding_appts = 0
    addons_count         = 0
    if _bsvc:
        appts = Appointment.query.filter_by(service_type_id=_bsvc.id).all()
        total_boarding_appts = len(appts)
        addons_count = sum(1 for a in appts if a.notes and 'Add-ons:' in a.notes)
    attach_rate   = round((addons_count / total_boarding_appts * 100) if total_boarding_appts else 0, 1)

    # Breakdown by addon type
    spa_bath_count  = 0
    nails_count     = 0
    both_count      = 0
    if _bsvc:
        for a in Appointment.query.filter_by(service_type_id=_bsvc.id).all():
            if not a.notes or 'Add-ons:' not in a.notes:
                continue
            n = a.notes.lower()
            has_bath  = 'spa bath' in n
            has_nails = 'nail' in n
            if has_bath and has_nails:
                both_count += 1
            elif has_bath:
                spa_bath_count += 1
            elif has_nails:
                nails_count += 1

    # ── 4. Revenue per customer (top 10) ──────────────────────────────────
    top_customers_raw = (db.session.query(
        Payment.customer_id,
        db.func.sum(Payment.amount).label('total')
    ).filter_by(status='paid')
     .group_by(Payment.customer_id)
     .order_by(db.func.sum(Payment.amount).desc())
     .limit(10).all())

    top_customer_labels  = []
    top_customer_amounts = []
    for row in top_customers_raw:
        c = User.query.get(row.customer_id)
        if c:
            top_customer_labels.append(f'{c.first_name} {c.last_name}')
            top_customer_amounts.append(float(row.total))

    # ── 5. Occupancy rate (last 60 days) ──────────────────────────────────
    from app.settings_service import get_kennel_capacity
    TOTAL_KENNELS = get_kennel_capacity()
    occ_labels      = []
    occ_values      = []
    for i in range(59, -1, -1):
        d = today - timedelta(days=i)
        count = Boarding.query.filter(
            Boarding.check_in_date  <= d,
            Boarding.check_out_date >= d,
            Boarding.status.in_(['active', 'completed'])
        ).count()
        occ_labels.append(d.strftime('%b %d'))
        occ_values.append(min(round(count / TOTAL_KENNELS * 100, 1), 100))

    # ── 6. Average length of stay ─────────────────────────────────────────
    stay_buckets = {'1 day': 0, '2–3 days': 0, '4–6 days': 0, '7–13 days': 0, '14+ days': 0}
    for b in Boarding.query.filter(Boarding.status == 'completed').all():
        days = _boarding_days_r(b)
        if   days <= 1:  stay_buckets['1 day']     += 1
        elif days <= 3:  stay_buckets['2–3 days']   += 1
        elif days <= 6:  stay_buckets['4–6 days']   += 1
        elif days <= 13: stay_buckets['7–13 days']  += 1
        else:            stay_buckets['14+ days']   += 1

    # ── 7. Daycare heatmap — avg attendance by day of week ────────────────
    day_counts = defaultdict(int)
    day_weeks  = defaultdict(set)
    for att in DaycareAttendance.query.filter(
        DaycareAttendance.check_out_time != None
    ).all():
        wd = att.check_in_time.strftime('%A')
        wk = att.check_in_time.strftime('%Y-W%U')
        day_counts[wd] += 1
        day_weeks[wd].add(wk)

    days_order  = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']
    heatmap_labels = days_order
    heatmap_values = []
    for d in days_order:
        weeks = len(day_weeks[d]) or 1
        heatmap_values.append(round(day_counts[d] / weeks, 1))

    # ── 8. New customer growth (last 12 months) ───────────────────────────
    growth_months = revenue_months[:]  # reuse same month labels
    growth_values = []
    for label in growth_months:
        from datetime import datetime as _dt
        ref = _dt.strptime(label, '%b %Y')
        count = User.query.filter(
            User.role == 'customer',
            db.extract('month', User.created_at) == ref.month,
            db.extract('year',  User.created_at) == ref.year
        ).count()
        growth_values.append(count)

    # ── 9. Retention vs churn ─────────────────────────────────────────────
    cutoff_active = today - timedelta(days=90)
    cutoff_churn  = today - timedelta(days=90)
    all_customers = User.query.filter_by(role='customer', is_active=True).all()

    active_count = 0
    at_risk_count = 0
    churned_count = 0

    for c in all_customers:
        last_b = Boarding.query.filter_by(user_id=c.id).order_by(Boarding.check_in_date.desc()).first()
        last_d = None
        for enr in c.pets:
            pass  # will query below
        # Last activity
        last_boarding  = Boarding.query.join(Pet).filter(Pet.user_id == c.id).order_by(Boarding.check_in_date.desc()).first()
        enr_ids        = [e.id for p in c.pets for e in p.enrollments]
        last_daycare   = None
        if enr_ids:
            last_daycare = DaycareAttendance.query.filter(
                DaycareAttendance.enrollment_id.in_(enr_ids)
            ).order_by(DaycareAttendance.check_in_time.desc()).first()

        last_activity = None
        if last_boarding:
            last_activity = last_boarding.check_in_date
        if last_daycare:
            ld = last_daycare.check_in_time.date()
            last_activity = max(last_activity, ld) if last_activity else ld

        if last_activity is None:
            churned_count += 1
        elif last_activity >= cutoff_active:
            active_count += 1
        elif last_activity >= today - timedelta(days=180):
            at_risk_count += 1
        else:
            churned_count += 1

    # ── 10. Summary KPIs ─────────────────────────────────────────────────
    total_revenue    = sum(p.amount for p in Payment.query.filter_by(status='paid').all())
    total_outstanding= sum(p.amount for p in Payment.query.filter_by(status='outstanding').all())
    total_boardings  = Boarding.query.filter_by(status='completed').count()
    total_customers  = User.query.filter_by(role='customer', is_active=True).count()
    total_pets       = Pet.query.filter_by(is_active=True).count()
    avg_stay         = 0
    stays = [_boarding_days_r(b) for b in Boarding.query.filter_by(status='completed').all()]
    if stays:
        avg_stay = round(sum(stays) / len(stays), 1)

    return render_template('admin/reports.html',
        today=today,
        # Revenue
        revenue_months=json.dumps(revenue_months),
        revenue_boarding=json.dumps(revenue_boarding),
        revenue_daycare=json.dumps(revenue_daycare),
        revenue_addons=json.dumps(revenue_addons),
        # Outstanding
        outstanding_labels=json.dumps(outstanding_labels),
        outstanding_amounts=json.dumps(outstanding_amounts),
        # Add-on attach rate
        attach_rate=attach_rate,
        total_boarding_appts=total_boarding_appts,
        addons_count=addons_count,
        spa_bath_count=spa_bath_count,
        nails_count=nails_count,
        both_count=both_count,
        # Top customers
        top_customer_labels=json.dumps(top_customer_labels),
        top_customer_amounts=json.dumps(top_customer_amounts),
        # Occupancy
        occ_labels=json.dumps(occ_labels),
        occ_values=json.dumps(occ_values),
        # Stay length
        stay_buckets=json.dumps(list(stay_buckets.keys())),
        stay_values=json.dumps(list(stay_buckets.values())),
        # Daycare heatmap
        heatmap_labels=json.dumps(heatmap_labels),
        heatmap_values=json.dumps(heatmap_values),
        # Growth
        growth_months=json.dumps(growth_months),
        growth_values=json.dumps(growth_values),
        # Retention
        active_count=active_count,
        at_risk_count=at_risk_count,
        churned_count=churned_count,
        # KPIs
        total_revenue=total_revenue,
        total_outstanding=total_outstanding,
        total_boardings=total_boardings,
        total_customers=total_customers,
        total_pets=total_pets,
        avg_stay=avg_stay,
        TOTAL_KENNELS=TOTAL_KENNELS,
        kennel_capacity=TOTAL_KENNELS,
    )


@bp.route('/appointments/<int:appt_id>/archive', methods=['POST'])
@login_required
@admin_required
def archive_appointment(appt_id):
    appt = Appointment.query.get_or_404(appt_id)
    appt.archived = True
    db.session.commit()
    flash(f'Appointment #{appt_id} archived.', 'success')
    return redirect(url_for('admin.appointments'))


@bp.route('/appointments/archived')
@login_required
@admin_required
def archived_appointments():
    appointments = Appointment.query.filter_by(archived=True).order_by(Appointment.appointment_date.desc()).all()
    return render_template('admin/appointments.html', appointments=appointments, show_archived=True)



@bp.route('/customers/<int:customer_id>/daycare/update', methods=['POST'])
@login_required
@admin_required
def update_daycare_schedule(customer_id):
    """Update daycare days for a customer's enrolled pets"""
    from app.models import DaycareEnrollment
    enrollments = DaycareEnrollment.query.join(DaycareEnrollment.pet).filter_by(user_id=customer_id).all()
    for enrollment in enrollments:
        prefix = f'enrollment_{enrollment.id}_'
        enrollment.monday    = bool(request.form.get(f'{prefix}monday'))
        enrollment.tuesday   = bool(request.form.get(f'{prefix}tuesday'))
        enrollment.wednesday = bool(request.form.get(f'{prefix}wednesday'))
        enrollment.thursday  = bool(request.form.get(f'{prefix}thursday'))
        enrollment.friday    = bool(request.form.get(f'{prefix}friday'))
        enrollment.saturday  = bool(request.form.get(f'{prefix}saturday'))
        enrollment.sunday    = bool(request.form.get(f'{prefix}sunday'))
    db.session.commit()
    try:
        from app.audit_service import audit
        customer = User.query.get(customer_id)
        cname = f'{customer.first_name} {customer.last_name}' if customer else f'Customer #{customer_id}'
        audit('customer.daycare_schedule_updated', 'customer', customer_id, cname,
              f'Daycare schedule updated for {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash('Daycare schedule updated.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))

# ============================================================
# SMS INBOX
# ============================================================

@bp.route('/inbox')
@login_required
@admin_required
def sms_inbox():
    """
    Show all SMS conversations grouped by customer account.
    Unknown senders (no matching User) are grouped separately.
    """
    from app.models import SmsMessage
    from sqlalchemy import func
    import json

    # Get the most recent message per user_id (known customers)
    known_threads = (
        db.session.query(
            SmsMessage.user_id,
            func.max(SmsMessage.created_at).label('last_at'),
            func.sum(
                db.case((
                    (SmsMessage.is_read == False) & (SmsMessage.direction == 'inbound'),
                    1
                ), else_=0)
            ).label('unread_count')
        )
        .filter(SmsMessage.user_id.isnot(None))
        .group_by(SmsMessage.user_id)
        .order_by(func.max(SmsMessage.created_at).desc())
        .all()
    )

    threads = []
    for row in known_threads:
        user = User.query.get(row.user_id)
        last_msg = (SmsMessage.query
                    .filter_by(user_id=row.user_id)
                    .order_by(SmsMessage.created_at.desc())
                    .first())
        threads.append({
            'user':         user,
            'last_message': last_msg,
            'unread_count': row.unread_count,
            'last_at':      row.last_at,
        })

    # Unknown senders (no user account matched)
    unknown_msgs = (SmsMessage.query
                    .filter_by(user_id=None, direction='inbound')
                    .order_by(SmsMessage.created_at.desc())
                    .all())

    # All active customers — for the ad-hoc message picker
    all_customers = (User.query
                     .filter_by(is_active=True, is_admin=False)
                     .order_by(User.last_name.asc(), User.first_name.asc())
                     .all())
    customers_json = json.dumps([
        {
            'id':         c.id,
            'name':       f'{c.first_name} {c.last_name}',
            'phone':      c.phone or '',
            'sms_opt_in': c.sms_opt_in,
        }
        for c in all_customers
    ])

    return render_template('admin/inbox.html',
                           threads=threads,
                           unknown_msgs=unknown_msgs,
                           customers_json=customers_json)


@bp.route('/sms/media-proxy')
@login_required
@admin_required
def sms_media_proxy():
    """Proxy Twilio MMS media URLs so the browser doesn't need Twilio credentials."""
    import requests as _req
    from flask import Response
    url = request.args.get('url', '').strip()
    if not url or 'twilio.com' not in url:
        return ('Forbidden', 403)
    try:
        r = _req.get(
            url,
            auth=(current_app.config.get('TWILIO_ACCOUNT_SID'),
                  current_app.config.get('TWILIO_AUTH_TOKEN')),
            timeout=10
        )
        return Response(r.content, content_type=r.headers.get('Content-Type', 'image/jpeg'))
    except Exception as e:
        current_app.logger.error(f'MMS proxy error: {e}')
        return ('Error fetching media', 502)


@bp.route('/sms-report')
@login_required
@admin_required
def sms_report():
    """SMS send counts broken down by category."""
    from app.models import SmsMessage
    from datetime import date, timedelta

    period = request.args.get('period', '30')  # 7, 30, 90, or 'all'

    query = SmsMessage.query
    if period != 'all':
        try:
            days = int(period)
            since = date.today() - timedelta(days=days)
            query = query.filter(SmsMessage.created_at >= since)
        except ValueError:
            pass

    all_msgs = query.order_by(SmsMessage.created_at.desc()).all()

    # ── Categorise each outbound message ────────────────────────────────────
    CATEGORIES = [
        # Marker-based (exact, highest priority)
        ('Vaccine Nudge',         lambda b: '[no-vaccine-nudge]' in b),
        ('No Pet Nudge',          lambda b: '[no-pet-nudge]' in b),
        ('Checkout Estimate',     lambda b: '[checkout-estimate]' in b),
        # Boarding
        ('Boarding Approved',     lambda b: 'boarding' in b and ('approved' in b or 'confirmed' in b) and 'cancelled' not in b),
        ('Boarding Cancelled',    lambda b: 'boarding' in b and 'cancelled' in b),
        ('Boarding Completed',    lambda b: 'stay is complete' in b or ('boarding' in b and 'complete' in b)),
        # Appointments (grooming etc.)
        ('Appt Confirmed',        lambda b: 'appointment' in b and 'confirmed' in b),
        ('Appt Cancelled',        lambda b: 'appointment' in b and 'cancelled' in b),
        ('Appt Reminder',         lambda b: 'appointment' in b and 'tomorrow' in b),
        # Daycare
        ('Daycare Check-In',      lambda b: 'daycare' in b and 'checked in' in b),
        ('Daycare Checkout',      lambda b: 'daycare' in b and ('checked out' in b or 'checkout' in b)),
        # Misc automated
        ('Password Reset',        lambda b: 'reset' in b and 'password' in b),
        ('Waitlist',              lambda b: 'waitlist' in b or 'waiting list' in b),
        ('Report Card',           lambda b: 'report card' in b),
        ('Incident Report',       lambda b: 'incident' in b and 'ruff life' in b),
        ('Welcome',               lambda b: 'welcome to ruff life' in b),
        ('SMS Opt-In',            lambda b: 'subscribed to sms' in b or 'msg & data rates' in b),
    ]

    def categorise(msg):
        body = (msg.body or '').lower()
        if msg.direction == 'inbound':
            return 'Inbound'
        for name, fn in CATEGORIES:
            if fn(body):
                return name
        return 'Other'

    counts   = {name: 0 for name, _ in CATEGORIES}
    counts['Inbound'] = 0
    counts['Other']   = 0
    total_out = 0
    total_in  = 0
    detail_msgs = []

    active_category = request.args.get('category', '')

    for msg in all_msgs:
        cat = categorise(msg)
        counts[cat] = counts.get(cat, 0) + 1
        if msg.direction == 'inbound':
            total_in += 1
        else:
            total_out += 1
        if active_category and cat == active_category:
            detail_msgs.append(msg)

    rows = [(name, counts[name]) for name, _ in CATEGORIES]
    rows += [('Inbound', counts['Inbound']), ('Other', counts['Other'])]

    # If no category filter, show all messages
    if not active_category:
        detail_msgs = all_msgs

    # ── Twilio cost lookup ───────────────────────────────────────────────────
    twilio_costs = None
    try:
        from twilio.rest import Client as TwilioClient
        tc = TwilioClient(
            current_app.config.get('TWILIO_ACCOUNT_SID'),
            current_app.config.get('TWILIO_AUTH_TOKEN')
        )
        kwargs = {}
        if period != 'all':
            kwargs['start_date'] = since
            kwargs['end_date']   = date.today()

        out_records = tc.usage.records.list(category='sms-outbound-longcode', **kwargs)
        in_records  = tc.usage.records.list(category='sms-inbound-longcode',  **kwargs)

        out_cost = sum(abs(float(r.price or 0)) for r in out_records)
        in_cost  = sum(abs(float(r.price or 0)) for r in in_records)
        twilio_costs = {
            'outbound': out_cost,
            'inbound':  in_cost,
            'total':    out_cost + in_cost,
            'currency': (out_records[0].price_unit if out_records else 'USD'),
        }
    except Exception as e:
        current_app.logger.warning(f'Twilio usage fetch failed: {e}')

    # ── Twilio account balance ───────────────────────────────────────────────
    twilio_balance = None
    try:
        from twilio.rest import Client as TwilioClient
        tc = TwilioClient(
            current_app.config.get('TWILIO_ACCOUNT_SID'),
            current_app.config.get('TWILIO_AUTH_TOKEN')
        )
        bal = tc.api.v2010.accounts(current_app.config.get('TWILIO_ACCOUNT_SID')).balance.fetch()
        twilio_balance = {'amount': float(bal.balance), 'currency': bal.currency}
    except Exception as e:
        current_app.logger.warning(f'Twilio balance fetch failed: {e}')

    # ── Daily usage chart (always last 30 days) ──────────────────────────────
    import json as _json
    from collections import defaultdict
    chart_since = date.today() - timedelta(days=29)
    msgs_30 = SmsMessage.query.filter(SmsMessage.created_at >= chart_since).all()
    daily_out_counts = defaultdict(int)
    daily_in_counts  = defaultdict(int)
    for m in msgs_30:
        day = m.created_at.date().isoformat()
        if m.direction == 'inbound':
            daily_in_counts[day] += 1
        else:
            daily_out_counts[day] += 1

    chart_labels  = [(chart_since + timedelta(days=i)).isoformat() for i in range(30)]
    chart_out_data = [daily_out_counts.get(d, 0) for d in chart_labels]
    chart_in_data  = [daily_in_counts.get(d, 0)  for d in chart_labels]

    # ── Run-rate projection ──────────────────────────────────────────────────
    run_rate = None
    if twilio_balance and twilio_costs:
        # Use the 30-day window for a stable daily cost average
        period_days = 30 if period == 'all' else int(period)
        avg_daily_cost = twilio_costs['total'] / max(period_days, 1)
        if avg_daily_cost > 0:
            days_left = twilio_balance['amount'] / avg_daily_cost
            run_rate = {
                'avg_daily_cost': avg_daily_cost,
                'days_left':      days_left,
                'exhausted_date': (date.today() + timedelta(days=days_left)).isoformat(),
            }

    return render_template('admin/sms_report.html',
        rows=rows, total_out=total_out, total_in=total_in,
        period=period, active_category=active_category,
        detail_msgs=detail_msgs, twilio_costs=twilio_costs,
        twilio_balance=twilio_balance,
        chart_labels=_json.dumps(chart_labels),
        chart_out_data=_json.dumps(chart_out_data),
        chart_in_data=_json.dumps(chart_in_data),
        run_rate=run_rate)


@bp.route('/inbox/adhoc', methods=['POST'])
@login_required
@admin_required
def sms_adhoc():
    """Send a one-off SMS to any customer, opened from the inbox."""
    from app.models import SmsMessage
    from app.sms_service import _normalize_phone
    from twilio.rest import Client

    user_id = request.form.get('user_id', '').strip()
    body    = request.form.get('body', '').strip()

    if not user_id or not body:
        flash('Customer and message are both required.', 'warning')
        return redirect(url_for('admin.sms_inbox'))

    customer = User.query.get_or_404(int(user_id))

    if not customer.phone:
        flash(f'{customer.first_name} does not have a phone number on file.', 'danger')
        return redirect(url_for('admin.sms_inbox'))

    try:
        account_sid = current_app.config.get('TWILIO_ACCOUNT_SID')
        auth_token  = current_app.config.get('TWILIO_AUTH_TOKEN')
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        to_e164     = _normalize_phone(customer.phone)

        client  = Client(account_sid, auth_token)
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        msg = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(msg)
        db.session.commit()
        flash(f'Message sent to {customer.first_name} {customer.last_name}.', 'success')
        return redirect(url_for('admin.sms_conversation', user_id=customer.id))

    except Exception as e:
        current_app.logger.error(f'Ad-hoc SMS failed for user {user_id}: {e}')
        flash(f'Failed to send message: {e}', 'danger')
        return redirect(url_for('admin.sms_inbox'))


@bp.route('/inbox/<int:user_id>')
@login_required
@admin_required
def sms_conversation(user_id):
    """View full SMS conversation with a specific customer."""
    from app.models import SmsMessage
    from datetime import date

    customer = User.query.get_or_404(user_id)
    messages = (SmsMessage.query
                .filter_by(user_id=user_id)
                .order_by(SmsMessage.created_at.asc())
                .all())

    # Mark all inbound messages as read
    (SmsMessage.query
     .filter_by(user_id=user_id, direction='inbound', is_read=False)
     .update({'is_read': True}))
    db.session.commit()

    return render_template('admin/inbox_conversation.html',
                           customer=customer,
                           messages=messages,
                           today=date.today())


@bp.route('/inbox/<int:user_id>/reply', methods=['POST'])
@login_required
@admin_required
def sms_reply(user_id):
    """Send an SMS reply to a customer from the admin inbox."""
    from app.models import SmsMessage
    from app.sms_service import _normalize_phone
    from twilio.rest import Client

    customer = User.query.get_or_404(user_id)
    body = request.form.get('body', '').strip()

    if not body:
        flash('Message cannot be empty.', 'warning')
        return redirect(url_for('admin.sms_conversation', user_id=user_id))

    if not customer.phone:
        flash(f'{customer.first_name} does not have a phone number on file.', 'danger')
        return redirect(url_for('admin.sms_conversation', user_id=user_id))

    try:
        account_sid = current_app.config.get('TWILIO_ACCOUNT_SID')
        auth_token  = current_app.config.get('TWILIO_AUTH_TOKEN')
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        to_e164     = _normalize_phone(customer.phone)

        client  = Client(account_sid, auth_token)
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        msg = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(msg)
        db.session.commit()
        flash('Message sent!', 'success')
    except Exception as e:
        current_app.logger.error(f'Admin SMS reply failed for user {user_id}: {e}')
        flash(f'Failed to send message: {e}', 'danger')

    return redirect(url_for('admin.sms_conversation', user_id=user_id))


@bp.route('/inbox/<int:user_id>/delete', methods=['POST'])
@login_required
@admin_required
def sms_delete_thread(user_id):
    """Delete all SMS messages in a conversation with a customer."""
    from app.models import SmsMessage
    SmsMessage.query.filter_by(user_id=user_id).delete()
    db.session.commit()
    flash('Conversation deleted.', 'success')
    return redirect(url_for('admin.sms_inbox'))


@bp.route('/inbox/unknown/<int:msg_id>/delete', methods=['POST'])
@login_required
@admin_required
def sms_delete_unknown(msg_id):
    """Delete a single unknown sender SMS message."""
    from app.models import SmsMessage
    msg = SmsMessage.query.get_or_404(msg_id)
    db.session.delete(msg)
    db.session.commit()
    flash('Message deleted.', 'success')
    return redirect(url_for('admin.sms_inbox'))
# ============================================================
# PET DETAIL + VACCINATION MANAGEMENT
# ============================================================

@bp.route('/pet/<int:pet_id>/staff-alert', methods=['POST'])
@login_required
@admin_required
def pet_staff_alert(pet_id):
    """AJAX: save or clear a pet's staff_alert note."""
    from app.models import Pet
    from flask import request as _req
    pet = Pet.query.get_or_404(pet_id)
    data = _req.get_json(silent=True) or {}
    note = (data.get('staff_alert') or '').strip()[:255]
    pet.staff_alert = note if note else None
    db.session.commit()
    return {'ok': True, 'staff_alert': pet.staff_alert}


@bp.route('/pets/<int:pet_id>/detail')
@login_required
@admin_required
def pet_detail(pet_id):
    """Pet detail page with vaccination records."""
    from app.models import Pet
    from app.rate_resolver import get_pet_boarding_rate, get_pet_daycare_rate, rate_source
    pet      = Pet.query.get_or_404(pet_id)
    customer = pet.owner

    effective_boarding_rate = get_pet_boarding_rate(pet, customer, is_additional=False)
    effective_daycare_rate  = get_pet_daycare_rate(pet, customer)
    rate_source_boarding    = rate_source(pet, customer, 'boarding')
    rate_source_daycare     = rate_source(pet, customer, 'daycare')

    return render_template('admin/pet_detail.html',
        pet=pet, now=datetime.now(),
        effective_boarding_rate=effective_boarding_rate,
        effective_daycare_rate=effective_daycare_rate,
        rate_source_boarding=rate_source_boarding,
        rate_source_daycare=rate_source_daycare)


@bp.route('/customers/<int:customer_id>/add-pet', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_add_pet(customer_id):
    """Add a pet to a customer's account from the admin side."""
    from app.models import Pet
    customer = User.query.get_or_404(customer_id)

    if request.method == 'POST':
        name        = request.form.get('name', '').strip()
        breed       = request.form.get('breed', '').strip() or None
        weight      = request.form.get('weight', type=float) or None
        temperament = request.form.get('temperament', 'calm')

        if not name:
            flash('Pet name is required.', 'danger')
            return redirect(url_for('admin.admin_add_pet', customer_id=customer_id))

        pet = Pet(
            user_id              = customer_id,
            name                 = name,
            breed                = breed,
            weight               = weight,
            age                  = request.form.get('age', type=int) or None,
            gender               = request.form.get('gender', '').strip() or None,
            temperament          = temperament,
            spayed_neutered      = request.form.get('spayed_neutered') == '1',
            vet_name             = request.form.get('vet_name', '').strip() or None,
            vet_phone            = request.form.get('vet_phone', '').strip() or None,
            medical_notes        = request.form.get('medical_notes', '').strip() or None,
            special_instructions = request.form.get('special_instructions', '').strip() or None,
            is_active            = True
        )
        db.session.add(pet)
        db.session.flush()  # get pet.id before commit

        # Handle pet photo upload
        upload_dir = os.path.join(current_app.root_path, 'static', 'uploads')
        os.makedirs(upload_dir, exist_ok=True)

        pet_photo = request.files.get('pet_photo')
        if pet_photo and pet_photo.filename:
            from werkzeug.utils import secure_filename
            filename = secure_filename(f'pet_{customer_id}_{pet.name}_{pet_photo.filename}')
            pet_photo.save(os.path.join(upload_dir, filename))
            pet.photo_path = filename

        vaccine_record = request.files.get('vaccine_record')
        if vaccine_record and vaccine_record.filename:
            from werkzeug.utils import secure_filename
            filename = secure_filename(f'vaccine_{customer_id}_{pet.name}_{vaccine_record.filename}')
            vaccine_record.save(os.path.join(upload_dir, filename))
            pet.vaccination_record_path = filename

        db.session.commit()

        # Mark onboarding complete if the customer now has at least one active pet
        if not customer.onboarding_complete:
            customer.onboarding_complete = True
            db.session.commit()

        try:
            from app.audit_service import audit
            audit('pet.created', 'pet', pet.id, name,
                  f'Pet {name} added to customer #{customer_id} by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'{name} added successfully! Add vaccination records below.', 'success')
        return redirect(url_for('admin.pet_detail', pet_id=pet.id))

    return render_template('admin/admin_add_pet.html', customer=customer)


@bp.route('/pets/<int:pet_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_pet(pet_id):
    """Edit a pet's basic info."""
    from app.models import Pet
    pet = Pet.query.get_or_404(pet_id)

    pet.name                 = request.form.get('name', '').strip() or pet.name
    pet.breed                = request.form.get('breed', '').strip() or None
    pet.gender               = request.form.get('gender', '').strip() or None
    pet.temperament          = request.form.get('temperament', '').strip() or None
    pet.vet_name             = request.form.get('vet_name', '').strip() or None
    pet.vet_phone            = request.form.get('vet_phone', '').strip() or None
    pet.special_instructions = request.form.get('special_instructions', '').strip() or None
    pet.medical_notes        = request.form.get('medical_notes', '').strip() or None
    pet.additional_notes     = request.form.get('additional_notes', '').strip() or None
    pet.spayed_neutered      = request.form.get('spayed_neutered') == '1'

    weight = request.form.get('weight', '').strip()
    pet.weight = float(weight) if weight else None

    age = request.form.get('age', '').strip()
    pet.age = int(age) if age else None

    # Handle optional photo upload
    photo = request.files.get('pet_photo')
    if photo and photo.filename:
        from werkzeug.utils import secure_filename
        upload_dir = os.path.join(current_app.root_path, 'static', 'uploads')
        os.makedirs(upload_dir, exist_ok=True)
        filename = secure_filename(f'pet_{pet.user_id}_{pet.id}_{photo.filename}')
        photo.save(os.path.join(upload_dir, filename))
        pet.photo_path = filename

    db.session.commit()
    try:
        from app.audit_service import audit
        audit('pet.updated', 'pet', pet_id, pet.name,
              f'Pet {pet.name} updated by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{pet.name} updated successfully.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


@bp.route('/pets/<int:pet_id>/upload-photo', methods=['POST'])
@login_required
@admin_required
def upload_pet_photo(pet_id):
    """Standalone pet photo upload from the admin pet detail page."""
    from app.models import Pet
    from werkzeug.utils import secure_filename
    pet = Pet.query.get_or_404(pet_id)

    photo = request.files.get('pet_photo')
    if not photo or not photo.filename:
        flash('No photo selected.', 'warning')
        return redirect(url_for('admin.pet_detail', pet_id=pet_id))

    upload_dir = os.path.join(current_app.root_path, 'static', 'uploads')
    os.makedirs(upload_dir, exist_ok=True)
    filename = secure_filename(f'pet_{pet.user_id}_{pet.id}_{photo.filename}')
    photo.save(os.path.join(upload_dir, filename))
    pet.photo_path = filename
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('pet.photo_uploaded', 'pet', pet_id, pet.name,
              f'Photo updated for {pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Photo updated for {pet.name}.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


def _vax_name_from_form():
    """Vaccine name from the staff form; uses the free-text box when 'Other' is selected."""
    name = request.form.get('vaccine_name', '').strip()
    if name == 'Other':
        name = request.form.get('other_vaccine_name', '').strip()
    return name


@bp.route('/pets/<int:pet_id>/vaccinations/add', methods=['POST'])
@login_required
@admin_required
def add_vaccination(pet_id):
    """Add a new vaccination record to a pet."""
    from app.models import Pet, VaccinationRecord
    from datetime import datetime
    Pet.query.get_or_404(pet_id)

    vax_date = request.form.get('vaccination_date', '').strip()
    exp_date = request.form.get('expiration_date', '').strip()

    if not vax_date or not exp_date:
        flash('Vaccination date and expiration date are required.', 'danger')
        return redirect(url_for('admin.pet_detail', pet_id=pet_id))

    rec = VaccinationRecord(
        pet_id           = pet_id,
        vaccine_name     = _vax_name_from_form(),
        vaccination_date = datetime.strptime(vax_date, '%Y-%m-%d').date() if vax_date else None,
        expiration_date  = datetime.strptime(exp_date, '%Y-%m-%d').date() if exp_date else None,
        veterinarian     = request.form.get('administered_by', '').strip() or None,
    )
    db.session.add(rec)
    db.session.flush()  # get rec.id before saving file

    # Handle document upload on creation
    doc = request.files.get('vax_document')
    if doc and doc.filename:
        from werkzeug.utils import secure_filename
        upload_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'vaccines')
        os.makedirs(upload_dir, exist_ok=True)
        filename = secure_filename(f'vax_{pet_id}_{rec.id}_{doc.filename}')
        doc.save(os.path.join(upload_dir, filename))
        rec.document_path = f'uploads/vaccines/{filename}'

    db.session.commit()

    # Auto-complete onboarding if the owner hasn't been marked complete yet
    # — staff added the pet and vaccinations outside the customer onboarding flow
    pet = Pet.query.get(pet_id)
    if pet and pet.owner and not pet.owner.onboarding_complete:
        has_pets = any(p.is_active for p in pet.owner.pets)
        if has_pets:
            pet.owner.onboarding_complete = True
            db.session.commit()

    try:
        from app.audit_service import audit
        audit('vaccination.created', 'vaccination', rec.id, rec.vaccine_name,
              f'{rec.vaccine_name} added for pet #{pet_id} by {current_user.first_name} {current_user.last_name}',
              {'expiration': str(rec.expiration_date)})
    except Exception: pass
    flash(f'{rec.vaccine_name} record added successfully.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


@bp.route('/pets/<int:pet_id>/vaccinations/ocr-scan', methods=['POST'])
@login_required
@admin_required
def ocr_scan_vaccination(pet_id):
    """Run OCR on the pet's stored vaccination document and return extracted records as JSON."""
    import json as _json, tempfile as _tmp
    from app.models import Pet
    from app.vacc_ocr import extract_vaccination_data

    pet = Pet.query.get_or_404(pet_id)
    cert_file = pet.vaccination_record_path or pet.vaccination_record
    if not cert_file:
        return _json.dumps({'error': 'No vaccination document on file for this pet.'}), 404, {'Content-Type': 'application/json'}

    file_path = os.path.join(current_app.root_path, 'static',
                             cert_file if cert_file.startswith('uploads/') else f'uploads/{cert_file}')
    if not os.path.exists(file_path):
        return _json.dumps({'error': 'Document file not found on server.'}), 404, {'Content-Type': 'application/json'}

    try:
        from app.vacc_ocr import _ocr_image, _ocr_pdf
        from pathlib import Path
        suffix = Path(file_path).suffix.lower()
        if suffix == '.pdf':
            raw_text = _ocr_pdf(file_path)
        else:
            raw_text = _ocr_image(file_path)

        records = extract_vaccination_data(file_path)
        serialised = []
        for r in records:
            serialised.append({
                'vaccine_name':     r.get('vaccine_name', ''),
                'vaccination_date': r['vaccination_date'].strftime('%Y-%m-%d') if r.get('vaccination_date') else '',
                'expiration_date':  r['expiration_date'].strftime('%Y-%m-%d')  if r.get('expiration_date')  else '',
                'confidence':       r.get('confidence', ''),
            })
        from app.audit_service import audit
        audit('vaccination.ocr_scanned', 'pet', pet.id, pet.name,
              f'Staff scanned vaccination document for {pet.name} — {len(serialised)} record(s) extracted by {current_user.first_name} {current_user.last_name}')
        return _json.dumps({'records': serialised, 'raw_text': raw_text}), 200, {'Content-Type': 'application/json'}
    except Exception as e:
        import traceback, logging as _log
        _log.getLogger(__name__).error(f'Admin OCR error pet={pet_id}: {e}\n{traceback.format_exc()}')
        return _json.dumps({'error': str(e)}), 500, {'Content-Type': 'application/json'}


@bp.route('/pets/<int:pet_id>/vaccinations/bulk-add', methods=['POST'])
@login_required
@admin_required
def bulk_add_vaccinations(pet_id):
    """Save multiple OCR-extracted vaccination records at once."""
    import json as _json
    from app.models import Pet, VaccinationRecord
    from datetime import datetime as _dt
    from app.audit_service import audit

    pet = Pet.query.get_or_404(pet_id)
    data = request.get_json(silent=True) or {}
    records = data.get('records', [])

    if not records:
        return _json.dumps({'error': 'No records provided.'}), 400, {'Content-Type': 'application/json'}

    saved = []
    for r in records:
        vax_date = r.get('vaccination_date', '').strip()
        exp_date = r.get('expiration_date', '').strip()
        name     = r.get('vaccine_name', '').strip()
        if not name or not vax_date or not exp_date:
            continue
        try:
            rec = VaccinationRecord(
                pet_id           = pet_id,
                vaccine_name     = name,
                vaccination_date = _dt.strptime(vax_date, '%Y-%m-%d').date(),
                expiration_date  = _dt.strptime(exp_date, '%Y-%m-%d').date(),
                veterinarian     = r.get('veterinarian', '').strip() or None,
            )
            db.session.add(rec)
            saved.append(name)
        except Exception:
            continue

    db.session.commit()

    audit('vaccination.bulk_imported', 'pet', pet.id, pet.name,
          f'{len(saved)} vaccination record(s) imported from OCR scan for {pet.name} by {current_user.first_name} {current_user.last_name}: {", ".join(saved)}')

    return _json.dumps({'saved': len(saved), 'names': saved}), 200, {'Content-Type': 'application/json'}


@bp.route('/vaccinations/<int:rec_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_vaccination(rec_id):
    """Edit an existing vaccination record."""
    from app.models import VaccinationRecord
    from datetime import datetime
    rec = VaccinationRecord.query.get_or_404(rec_id)

    vax_date = request.form.get('vaccination_date', '').strip()
    exp_date = request.form.get('expiration_date', '').strip()

    rec.vaccine_name     = _vax_name_from_form() or rec.vaccine_name
    rec.vaccination_date = datetime.strptime(vax_date, '%Y-%m-%d').date() if vax_date else rec.vaccination_date
    rec.expiration_date  = datetime.strptime(exp_date, '%Y-%m-%d').date() if exp_date else rec.expiration_date
    rec.veterinarian     = request.form.get('administered_by', '').strip() or None

    # Handle document upload
    doc = request.files.get('vax_document')
    if doc and doc.filename:
        from werkzeug.utils import secure_filename
        upload_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'vaccines')
        os.makedirs(upload_dir, exist_ok=True)
        filename = secure_filename(f'vax_{rec.pet_id}_{rec.id}_{doc.filename}')
        doc.save(os.path.join(upload_dir, filename))
        rec.document_path = f'uploads/vaccines/{filename}'

    db.session.commit()
    try:
        from app.audit_service import audit
        audit('vaccination.updated', 'vaccination', rec_id, rec.vaccine_name,
              f'{rec.vaccine_name} updated for pet #{rec.pet_id} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'{rec.vaccine_name} record updated successfully.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=rec.pet_id))


@bp.route('/vaccinations/<int:rec_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_vaccination(rec_id):
    """Delete a vaccination record."""
    from app.models import VaccinationRecord
    rec = VaccinationRecord.query.get_or_404(rec_id)
    pet_id = rec.pet_id
    db.session.delete(rec)
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('vaccination.deleted', 'vaccination', rec_id, 'Vaccination Record',
              f'Vaccination record #{rec_id} deleted for pet #{pet_id} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash('Vaccination record deleted.', 'success')
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


@bp.route('/pet/<int:pet_id>/acknowledge-vacc-alert', methods=['POST'])
@login_required
def acknowledge_vacc_alert(pet_id):
    """Staff acknowledges a vaccination expiry alert for a pet."""
    from app.models import Pet
    from datetime import datetime
    pet = Pet.query.get_or_404(pet_id)
    reset = request.args.get('reset') == '1'
    if reset:
        pet.vacc_alert_acknowledged = False
        pet.vacc_alert_ack_at = None
        pet.vacc_alert_ack_by = None
        flash(f'Vaccination alert for {pet.name} has been reset.', 'info')
    else:
        pet.vacc_alert_acknowledged = True
        pet.vacc_alert_ack_at = datetime.now()
        pet.vacc_alert_ack_by = f'{current_user.first_name} {current_user.last_name}'
        flash(f'Vaccination alert for {pet.name} acknowledged.', 'success')
    db.session.commit()
    return redirect(url_for('admin.pet_detail', pet_id=pet_id))


# ============================================================
# GALLERY
# ============================================================

@bp.route('/gallery/upload', methods=['POST'])
@login_required
@admin_required
def gallery_upload():
    """Upload a photo to the public gallery."""
    import os
    from werkzeug.utils import secure_filename
    from app.models import GalleryPhoto

    photo = request.files.get('photo')
    caption  = request.form.get('caption', '').strip()
    category = request.form.get('category', 'General').strip()

    if not photo or not photo.filename:
        flash('No photo selected.', 'danger')
        return redirect(url_for('public.gallery'))

    gallery_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'gallery')
    os.makedirs(gallery_dir, exist_ok=True)

    filename = secure_filename(photo.filename)
    # Prefix with timestamp to avoid collisions
    from datetime import datetime
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    filename = f'{timestamp}_{filename}'
    photo.save(os.path.join(gallery_dir, filename))

    rec = GalleryPhoto(filename=filename, caption=caption, category=category)
    db.session.add(rec)
    db.session.commit()
    flash('Photo uploaded successfully!', 'success')
    return redirect(url_for('public.gallery'))


@bp.route('/gallery/<int:photo_id>/delete', methods=['POST'])
@login_required
@admin_required
def gallery_delete(photo_id):
    """Delete a gallery photo."""
    import os
    from app.models import GalleryPhoto

    photo = GalleryPhoto.query.get_or_404(photo_id)
    filepath = os.path.join(current_app.root_path, 'static', 'uploads', 'gallery', photo.filename)
    if os.path.exists(filepath):
        os.remove(filepath)
    db.session.delete(photo)
    db.session.commit()
    flash('Photo deleted.', 'success')
    return redirect(url_for('public.gallery'))


# ── HOMEPAGE PHOTO MANAGEMENT ────────────────────────────────────────────────

@bp.route('/site/homepage-photo', methods=['GET'])
@login_required
@admin_required
def homepage_photo_settings():
    """Show the homepage hero photo management page."""
    import os
    img_dir   = os.path.join(current_app.root_path, 'static', 'img')
    has_backup = os.path.exists(os.path.join(img_dir, 'homepage_default.jpg'))
    current_url = url_for('static', filename='img/homepage.jpg')
    return render_template('admin/homepage_photo.html',
                           current_url=current_url,
                           current_filename='homepage.jpg',
                           has_backup=has_backup)


@bp.route('/site/homepage-photo/upload', methods=['POST'])
@login_required
@admin_required
def homepage_photo_upload():
    """Replace static/img/homepage.jpg directly so the change is live regardless of caching."""
    import os, shutil
    from PIL import Image as _PILImage

    photo = request.files.get('photo')
    if not photo or not photo.filename:
        flash('No photo selected.', 'danger')
        return redirect(url_for('admin.homepage_photo_settings'))

    allowed = {'jpg', 'jpeg', 'png', 'gif', 'webp'}
    ext = photo.filename.rsplit('.', 1)[-1].lower()
    if ext not in allowed:
        flash('Invalid file type. Please upload a JPG, PNG, GIF, or WebP image.', 'danger')
        return redirect(url_for('admin.homepage_photo_settings'))

    img_dir      = os.path.join(current_app.root_path, 'static', 'img')
    target       = os.path.join(img_dir, 'homepage.jpg')
    backup       = os.path.join(img_dir, 'homepage_default.jpg')

    # Back up original default the first time only
    if not os.path.exists(backup) and os.path.exists(target):
        shutil.copy2(target, backup)

    # Save upload, convert to JPEG so the filename stays homepage.jpg
    try:
        img = _PILImage.open(photo.stream).convert('RGB')
        img.save(target, 'JPEG', quality=90)
    except Exception as e:
        current_app.logger.error(f'Homepage photo save error: {e}')
        flash('Could not process image. Please try a different file.', 'danger')
        return redirect(url_for('admin.homepage_photo_settings'))

    flash('Homepage photo updated! Changes are live immediately.', 'success')
    return redirect(url_for('admin.homepage_photo_settings'))


@bp.route('/site/homepage-photo/reset', methods=['POST'])
@login_required
@admin_required
def homepage_photo_reset():
    """Restore the original default homepage photo."""
    import os, shutil
    img_dir = os.path.join(current_app.root_path, 'static', 'img')
    backup  = os.path.join(img_dir, 'homepage_default.jpg')
    target  = os.path.join(img_dir, 'homepage.jpg')
    if os.path.exists(backup):
        shutil.copy2(backup, target)
        flash('Homepage photo reset to default.', 'info')
    else:
        flash('No backup found — original default was never changed.', 'warning')
    return redirect(url_for('admin.homepage_photo_settings'))


@bp.route('/inbox/unread-count')
@login_required
@admin_required
def inbox_unread_count():
    """Lightweight endpoint for real-time badge polling."""
    from app.models import SmsMessage
    count = SmsMessage.query.filter_by(direction='inbound', is_read=False).count()
    return jsonify({'unread': count})


# ============================================================
# REPORT CARDS
# ============================================================

@bp.route('/report-cards')
@login_required
@staff_required
def report_cards():
    """
    Daily roster — today's daycare attendees and current boarding guests.
    Staff selects a pet and fills out their report card from here.
    """
    from app.models import DaycareAttendance, Boarding, ReportCard
    from datetime import date

    today = date.today()

    # Today's daycare check-ins — filter out any orphaned records
    daycare_today = [a for a in (DaycareAttendance.query
        .filter(db.func.date(DaycareAttendance.check_in_time) == today)
        .order_by(DaycareAttendance.check_in_time.asc())
        .all())
        if a is not None and a.enrollment is not None and a.enrollment.pet is not None]

    # Current boarding guests — only physically checked in
    boarding_active = (Boarding.query
        .filter_by(status='active', checked_in=True)
        .filter(Boarding.check_in_date <= today)
        .filter(Boarding.check_out_date >= today)
        .order_by(Boarding.check_in_date.asc())
        .all())

    # Build set of attendance IDs that have a sent report card today.
    # Use pet_id as the key — if any card was sent for this pet today, mark it.
    pets_with_sent_cards = {
        rc.pet_id for rc in ReportCard.query
        .filter_by(card_date=today)
        .filter(ReportCard.sent_at.isnot(None))
        .all()
    }

    # Map to attendance IDs — only the most recent attendance per pet gets the badge
    latest_att_per_pet = {}
    for att in daycare_today:
        if att.enrollment and att.enrollment.pet:
            pet_id = att.enrollment.pet.id
            if pet_id not in latest_att_per_pet:
                latest_att_per_pet[pet_id] = att
            elif att.check_in_time > latest_att_per_pet[pet_id].check_in_time:
                latest_att_per_pet[pet_id] = att

    sent_today = {
        att.id
        for pet_id, att in latest_att_per_pet.items()
        if pet_id in pets_with_sent_cards and att.id is not None
    }
    # Also include pet_ids directly so boarding section (which has no att variable) works
    sent_today |= pets_with_sent_cards

    return render_template('admin/report_cards.html',
                           daycare_today=daycare_today,
                           boarding_active=boarding_active,
                           sent_today=sent_today,
                           today=today)


@bp.route('/report-cards/create/<string:card_type>/<int:pet_id>', methods=['GET', 'POST'])
@login_required
@staff_required
def create_report_card(card_type, pet_id):
    """Create or edit a report card for a pet."""
    from app.models import Pet, ReportCard
    from datetime import date
    import secrets

    pet   = Pet.query.get_or_404(pet_id)
    today = date.today()

    # Check if one already exists for today
    existing = ReportCard.query.filter_by(
        pet_id=pet_id, card_date=today, card_type=card_type
    ).first()

    if request.method == 'POST':
        rc = existing or ReportCard(
            pet_id    = pet_id,
            card_type = card_type,
            card_date = today,
            token     = secrets.token_urlsafe(32)
        )

        rc.mood         = request.form.get('mood')
        rc.energy       = request.form.get('energy')
        rc.played_well  = request.form.get('played_well')
        rc.hydrated     = request.form.get('hydrated') == '1'
        rc.notes        = request.form.get('notes', '').strip() or None

        if card_type == 'boarding':
            rc.appetite          = request.form.get('appetite')
            rc.sleep             = request.form.get('sleep')
            rc.temperament       = request.form.get('temperament')
            rc.medications_given = request.form.get('medications_given') == '1'
            rc.bathroom          = request.form.get('bathroom')

        # Handle photo upload
        photo = request.files.get('photo')
        if photo and photo.filename:
            import os
            from werkzeug.utils import secure_filename
            from datetime import datetime as dt
            rc_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'report_cards')
            os.makedirs(rc_dir, exist_ok=True)
            filename = f'{dt.now().strftime("%Y%m%d%H%M%S")}_{secure_filename(photo.filename)}'
            photo.save(os.path.join(rc_dir, filename))
            rc.photo_filename = filename

        if not existing:
            db.session.add(rc)
        db.session.commit()

        # Send SMS if requested
        if request.form.get('send_sms') == '1':
            from app.sms_service import _send, _normalize_phone
            from app.models import SmsMessage
            from datetime import datetime as dt
            try:
                owner      = pet.owner
                from_number = current_app.config.get('TWILIO_PHONE_NUMBER', '')
                to_e164     = _normalize_phone(owner.phone) if owner and owner.phone else None

                if to_e164:
                    from twilio.rest import Client
                    account_sid = current_app.config.get('TWILIO_ACCOUNT_SID')
                    auth_token  = current_app.config.get('TWILIO_AUTH_TOKEN')
                    card_type_label = 'daycare' if card_type == 'daycare' else 'boarding'
                    body = (
                        f"\U0001f43e {pet.name}'s {card_type_label} report card is in! "
                        f"See how their day went: https://rufflife.app/report/{rc.token}"
                    )
                    client  = Client(account_sid, auth_token)
                    message = client.messages.create(body=body, from_=from_number, to=to_e164)

                    # Log to SmsMessage
                    sms_log = SmsMessage(
                        user_id     = owner.id if owner else None,
                        direction   = 'outbound',
                        from_number = from_number,
                        to_number   = to_e164,
                        body        = body,
                        twilio_sid  = message.sid,
                        is_read     = True
                    )
                    db.session.add(sms_log)
                    rc.sent_at = dt.now()
                    db.session.commit()
                    try:
                        from app.audit_service import audit
                        audit('report_card.sent', 'report_card', rc.id, pet.name,
                              f'Report card sent for {pet.name} by {current_user.first_name} {current_user.last_name}')
                    except Exception: pass
                    flash(f'Report card for {pet.name} saved and SMS sent! 🐾', 'success')
                else:
                    flash(f'Report card saved. No phone number on file — SMS not sent.', 'warning')
            except Exception as e:
                current_app.logger.error(f'Report card SMS failed for pet {pet_id}: {e}')
                flash(f'Report card saved but SMS failed: {e}', 'warning')
        else:
            flash(f'Report card for {pet.name} saved.', 'success')

        return redirect(url_for('admin.report_cards'))

    default_notes = _biz_setting('report_card_default_notes')
    return render_template('admin/report_card_form.html',
                           pet=pet,
                           card_type=card_type,
                           existing=existing,
                           today=today,
                           default_notes=default_notes)


@bp.route('/report-cards/history/<int:pet_id>')
@login_required
@staff_required
def report_card_history(pet_id):
    """View all report cards for a pet."""
    from app.models import Pet, ReportCard
    pet   = Pet.query.get_or_404(pet_id)
    cards = ReportCard.query.filter_by(pet_id=pet_id).order_by(ReportCard.card_date.desc()).all()
    return render_template('admin/report_card_history.html', pet=pet, cards=cards)


@bp.route('/report-cards/view/<int:card_id>')
@login_required
@admin_required
def view_report_card(card_id):
    """View a single report card."""
    from app.models import ReportCard
    rc  = ReportCard.query.get_or_404(card_id)
    pet = rc.pet
    return render_template('admin/view_report_card.html', rc=rc, pet=pet)

# ============================================================
# BROADCAST SMS
# ============================================================

@bp.route('/inbox/broadcast', methods=['GET', 'POST'])
@login_required
@admin_required
def sms_broadcast():
    """Send a mass SMS to a selected group of customers."""
    from app.models import SmsMessage
    from datetime import date

    # Build audience options
    today = date.today()

    # All opted-in customers
    opted_in = User.query.filter_by(sms_opt_in=True, is_admin=False, is_active=True).all()

    # Active daycare enrollments (unique owners)
    daycare_owners = (db.session.query(User)
        .join(Pet, Pet.user_id == User.id)
        .join(DaycareEnrollment, DaycareEnrollment.pet_id == Pet.id)
        .filter(DaycareEnrollment.active == True)
        .distinct()
        .all())

    # Current boarding guests (unique owners)
    from app.models import Boarding
    boarding_owners = (db.session.query(User)
        .join(Pet, Pet.user_id == User.id)
        .join(Boarding, Boarding.pet_id == Pet.id)
        .filter(Boarding.status == 'active', Boarding.check_in_date <= today, Boarding.check_out_date >= today)
        .distinct()
        .all())

    if request.method == 'POST':
        audience   = request.form.get('audience')
        message    = request.form.get('message', '').strip()
        confirm    = request.form.get('confirm') == '1'

        if not message:
            flash('Message cannot be empty.', 'danger')
            return redirect(url_for('admin.sms_broadcast'))

        # Resolve recipient list
        if audience == 'opted_in':
            recipients = opted_in
            label      = 'All opted-in customers'
        elif audience == 'daycare':
            recipients = daycare_owners
            label      = 'Active daycare enrollments'
        elif audience == 'boarding':
            recipients = boarding_owners
            label      = 'Current boarding guests'
        elif audience == 'boarding_dates':
            # Date-range boarding broadcast
            from datetime import date as _date
            try:
                date_from = _date.fromisoformat(request.form.get('date_from', ''))
                date_to   = _date.fromisoformat(request.form.get('date_to', ''))
            except ValueError:
                flash('Please enter valid From and To dates.', 'danger')
                return redirect(url_for('admin.sms_broadcast'))
            if date_to < date_from:
                flash('The end date must be on or after the start date.', 'danger')
                return redirect(url_for('admin.sms_broadcast'))
            # Owners with any boarding that overlaps the date window
            recipients = (db.session.query(User)
                .join(Pet, Pet.user_id == User.id)
                .join(Boarding, Boarding.pet_id == Pet.id)
                .filter(
                    Boarding.status.in_(['active', 'scheduled']),
                    Boarding.check_in_date  <= date_to,
                    Boarding.check_out_date >= date_from,
                )
                .distinct()
                .all())
            label = (f'Boarding guests {date_from.strftime("%b")} {date_from.day}–'
                     f'{date_to.strftime("%b")} {date_to.day}, {date_to.year}')
            # Encode dates into audience string for the confirm hidden field
            audience = f'boarding_dates|{date_from}|{date_to}'
        elif audience and audience.startswith('boarding_dates|'):
            # Confirm step — dates already encoded in audience field
            from datetime import date as _date
            _, df_str, dt_str = audience.split('|')
            date_from  = _date.fromisoformat(df_str)
            date_to    = _date.fromisoformat(dt_str)
            recipients = (db.session.query(User)
                .join(Pet, Pet.user_id == User.id)
                .join(Boarding, Boarding.pet_id == Pet.id)
                .filter(
                    Boarding.status.in_(['active', 'scheduled']),
                    Boarding.check_in_date  <= date_to,
                    Boarding.check_out_date >= date_from,
                )
                .distinct()
                .all())
            label = (f'Boarding guests {date_from.strftime("%b")} {date_from.day}–'
                     f'{date_to.strftime("%b")} {date_to.day}, {date_to.year}')
        else:
            flash('Invalid audience selection.', 'danger')
            return redirect(url_for('admin.sms_broadcast'))

        # Preview step — show who will receive it before sending
        if not confirm:
            return render_template('admin/sms_broadcast.html',
                                   opted_in=opted_in,
                                   daycare_owners=daycare_owners,
                                   boarding_owners=boarding_owners,
                                   preview_recipients=recipients,
                                   preview_message=message,
                                   preview_audience=audience,
                                   preview_label=label)

        # Send step — confirmed, fire messages
        from twilio.rest import Client
        from app.sms_service import _normalize_phone
        account_sid = current_app.config.get('TWILIO_ACCOUNT_SID')
        auth_token  = current_app.config.get('TWILIO_AUTH_TOKEN')
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        client      = Client(account_sid, auth_token)

        sent  = 0
        skipped = 0
        for user in recipients:
            if not user.phone:
                skipped += 1
                continue
            to_e164 = _normalize_phone(user.phone)
            if not to_e164:
                skipped += 1
                continue
            try:
                msg = client.messages.create(body=message, from_=from_number, to=to_e164)
                log = SmsMessage(
                    user_id     = user.id,
                    direction   = 'outbound',
                    from_number = from_number,
                    to_number   = to_e164,
                    body        = message,
                    twilio_sid  = msg.sid,
                    is_read     = True
                )
                db.session.add(log)
                sent += 1
            except Exception as e:
                current_app.logger.error(f'Broadcast SMS failed for user {user.id}: {e}')
                skipped += 1

        db.session.commit()
        try:
            from app.audit_service import audit
            audit('sms.broadcast', 'sms', None, audience,
                  f'Broadcast SMS sent to {audience} — {sent} delivered, {skipped} skipped by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Broadcast sent! {sent} message(s) delivered, {skipped} skipped (no phone/error).', 'success')
        return redirect(url_for('admin.sms_inbox'))

    return render_template('admin/sms_broadcast.html',
                           opted_in=opted_in,
                           daycare_owners=daycare_owners,
                           boarding_owners=boarding_owners,
                           preview_recipients=None,
                           preview_message=None,
                           preview_audience=None,
                           preview_label=None)


# ============================================================
# BOARDING SMS REMINDERS
# ============================================================

@bp.route('/boarding/send-reminders', methods=['POST'])
@login_required
@admin_required
def send_boarding_reminders():
    """
    Send SMS reminders to customers whose boarding check-in is 6–7 hours away.
    Designed to be called once per hour by Windows Task Scheduler (or similar).
    Uses a secret key so it can also be called headlessly without a session cookie.
    """
    from app.models import Boarding
    from app.sms_service import _normalize_phone
    from datetime import datetime as _dt, timedelta as _td, date as _date
    from twilio.rest import Client

    now        = _dt.now()
    window_lo  = now + _td(hours=6)
    window_hi  = now + _td(hours=7)
    today      = _date.today()
    tomorrow   = today + _td(days=1)

    # Find boardings whose drop-off falls in the 6–7 hour window and whose
    # reminder hasn't been sent yet.
    candidates = Boarding.query.filter(
        Boarding.status == 'scheduled',
        Boarding.sms_reminder_sent == False,
        Boarding.check_in_date.in_([today, tomorrow]),
    ).all()

    sent = 0
    skipped = 0
    for b in candidates:
        if not b.check_in_time:
            skipped += 1
            continue

        # Build a datetime for the check-in and test it against the window
        try:
            checkin_dt = _dt.combine(b.check_in_date,
                                     _dt.strptime(b.check_in_time, '%H:%M').time())
        except ValueError:
            skipped += 1
            continue

        if not (window_lo <= checkin_dt <= window_hi):
            skipped += 1
            continue

        customer = b.user
        if not customer or not customer.phone:
            skipped += 1
            b.sms_reminder_sent = True  # mark so we don't keep retrying
            continue

        pet_name   = b.pet.name if b.pet else 'your pet'
        time_label = _dt.strptime(b.check_in_time, '%H:%M').strftime('%I:%M %p').lstrip('0')
        body = (
            f"Hi {customer.first_name}! Just a reminder that {pet_name}'s "
            f"boarding drop-off at Ruff Life Retreat is today at {time_label}. "
            f"We're looking forward to seeing you! Questions? Call (912) 648-2295."
        )

        try:
            account_sid = current_app.config.get('TWILIO_ACCOUNT_SID')
            auth_token  = current_app.config.get('TWILIO_AUTH_TOKEN')
            from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
            to_e164     = _normalize_phone(customer.phone)

            if not to_e164:
                skipped += 1
                b.sms_reminder_sent = True
                continue

            client  = Client(account_sid, auth_token)
            msg     = client.messages.create(body=body, from_=from_number, to=to_e164)

            from app.models import SmsMessage
            log = SmsMessage(
                user_id     = customer.id,
                direction   = 'outbound',
                from_number = from_number,
                to_number   = to_e164,
                body        = body,
                twilio_sid  = msg.sid,
                is_read     = True,
            )
            db.session.add(log)
            b.sms_reminder_sent = True
            sent += 1

        except Exception as e:
            current_app.logger.error(f'Boarding reminder SMS failed for boarding {b.id}: {e}')
            skipped += 1

    db.session.commit()

    try:
        from app.audit_service import audit
        audit('sms.boarding_reminders', 'sms', None, 'reminders',
              f'Boarding reminders run: {sent} sent, {skipped} skipped')
    except Exception:
        pass

    return {'ok': True, 'sent': sent, 'skipped': skipped}, 200


# Headless endpoint — called by Windows Task Scheduler with a secret key,
# no login session required.
@bp.route('/boarding/send-reminders-auto', methods=['POST'])
def send_boarding_reminders_auto():
    """
    Same logic as send_boarding_reminders but authenticated by a secret key
    so Windows Task Scheduler can call it without a browser session.
    """
    import os
    secret = current_app.config.get('REMINDER_SECRET', '')
    if not secret or request.headers.get('X-Reminder-Secret') != secret:
        return {'ok': False, 'error': 'Unauthorized'}, 403

    # Delegate to the main logic by temporarily faking admin context
    from app.models import Boarding
    from app.sms_service import _normalize_phone
    from datetime import datetime as _dt, timedelta as _td, date as _date
    from twilio.rest import Client

    now       = _dt.now()
    window_lo = now + _td(hours=6)
    window_hi = now + _td(hours=7)
    today     = _date.today()
    tomorrow  = today + _td(days=1)

    candidates = Boarding.query.filter(
        Boarding.status == 'scheduled',
        Boarding.sms_reminder_sent == False,
        Boarding.check_in_date.in_([today, tomorrow]),
    ).all()

    sent = skipped = 0
    for b in candidates:
        if not b.check_in_time:
            skipped += 1
            continue
        try:
            checkin_dt = _dt.combine(b.check_in_date,
                                     _dt.strptime(b.check_in_time, '%H:%M').time())
        except ValueError:
            skipped += 1
            continue
        if not (window_lo <= checkin_dt <= window_hi):
            skipped += 1
            continue

        customer = b.user
        if not customer or not customer.phone:
            b.sms_reminder_sent = True
            skipped += 1
            continue

        pet_name   = b.pet.name if b.pet else 'your pet'
        time_label = _dt.strptime(b.check_in_time, '%H:%M').strftime('%I:%M %p').lstrip('0')
        body = (
            f"Hi {customer.first_name}! Just a reminder that {pet_name}'s "
            f"boarding drop-off at Ruff Life Retreat is today at {time_label}. "
            f"We're looking forward to seeing you! Questions? Call (912) 648-2295."
        )
        try:
            to_e164 = _normalize_phone(customer.phone)
            if not to_e164:
                b.sms_reminder_sent = True
                skipped += 1
                continue
            client = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                            current_app.config.get('TWILIO_AUTH_TOKEN'))
            msg    = client.messages.create(
                body=body,
                from_=current_app.config.get('TWILIO_PHONE_NUMBER'),
                to=to_e164,
            )
            from app.models import SmsMessage
            db.session.add(SmsMessage(
                user_id=customer.id, direction='outbound',
                from_number=current_app.config.get('TWILIO_PHONE_NUMBER'),
                to_number=to_e164, body=body, twilio_sid=msg.sid, is_read=True,
            ))
            b.sms_reminder_sent = True
            sent += 1
        except Exception as e:
            current_app.logger.error(f'Auto reminder failed boarding {b.id}: {e}')
            skipped += 1

    db.session.commit()
    return {'ok': True, 'sent': sent, 'skipped': skipped}, 200


# ============================================================
# KNOWLEDGE BASE
# ============================================================

KB_CATEGORIES = [
    'Getting Started',
    'Daycare',
    'Boarding',
    'Customers',
    'SMS & Messaging',
    'Report Cards',
    'Vaccinations',
    'Payments',
    'Troubleshooting',
]

@bp.route('/kb')
@login_required
@admin_required
def kb_index():
    """Knowledge base home — browse and search articles."""
    from app.models import KnowledgeArticle
    q = request.args.get('q', '').strip()
    category = request.args.get('category', '').strip()

    query = KnowledgeArticle.query

    if q:
        search = f'%{q}%'
        query = query.filter(
            db.or_(
                KnowledgeArticle.title.ilike(search),
                KnowledgeArticle.content.ilike(search)
            )
        )
    if category:
        query = query.filter_by(category=category)

    articles = query.order_by(
        KnowledgeArticle.pinned.desc(),
        KnowledgeArticle.category.asc(),
        KnowledgeArticle.title.asc()
    ).all()

    pinned   = [a for a in articles if a.pinned and not q and not category]
    unpinned = [a for a in articles if not a.pinned or q or category]

    # Group unpinned by category
    from itertools import groupby
    grouped = {}
    for a in sorted(unpinned, key=lambda x: x.category):
        grouped.setdefault(a.category, []).append(a)

    return render_template('admin/kb_index.html',
                           pinned=pinned,
                           grouped=grouped,
                           categories=KB_CATEGORIES,
                           q=q,
                           category=category,
                           total=len(articles))


@bp.route('/kb/article/<int:article_id>')
@login_required
@admin_required
def kb_article(article_id):
    """View a single knowledge base article."""
    from app.models import KnowledgeArticle
    article = KnowledgeArticle.query.get_or_404(article_id)
    # Related articles in same category
    related = (KnowledgeArticle.query
               .filter_by(category=article.category)
               .filter(KnowledgeArticle.id != article_id)
               .order_by(KnowledgeArticle.title.asc())
               .limit(5).all())
    return render_template('admin/kb_article.html',
                           article=article,
                           related=related)


@bp.route('/kb/new', methods=['GET', 'POST'])
@login_required
@admin_required
def kb_new():
    """Create a new knowledge base article."""
    from app.models import KnowledgeArticle
    if request.method == 'POST':
        article = KnowledgeArticle(
            title      = request.form.get('title', '').strip(),
            category   = request.form.get('category', '').strip(),
            content    = request.form.get('content', '').strip(),
            pinned     = request.form.get('pinned') == '1',
            created_by = current_user.id
        )
        db.session.add(article)
        db.session.commit()
        flash(f'Article "{article.title}" created.', 'success')
        return redirect(url_for('admin.kb_article', article_id=article.id))

    return render_template('admin/kb_edit.html',
                           article=None,
                           categories=KB_CATEGORIES)


@bp.route('/kb/article/<int:article_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def kb_edit(article_id):
    """Edit an existing knowledge base article."""
    from app.models import KnowledgeArticle
    from datetime import datetime as dt
    article = KnowledgeArticle.query.get_or_404(article_id)

    if request.method == 'POST':
        article.title    = request.form.get('title', '').strip()
        article.category = request.form.get('category', '').strip()
        article.content  = request.form.get('content', '').strip()
        article.pinned   = request.form.get('pinned') == '1'
        article.updated_at = dt.now()
        db.session.commit()
        flash(f'Article updated.', 'success')
        return redirect(url_for('admin.kb_article', article_id=article.id))

    return render_template('admin/kb_edit.html',
                           article=article,
                           categories=KB_CATEGORIES)


@bp.route('/kb/article/<int:article_id>/delete', methods=['POST'])
@login_required
@admin_required
def kb_delete(article_id):
    """Delete a knowledge base article."""
    from app.models import KnowledgeArticle
    article = KnowledgeArticle.query.get_or_404(article_id)
    title   = article.title
    db.session.delete(article)
    db.session.commit()
    flash(f'Article "{title}" deleted.', 'success')
    return redirect(url_for('admin.kb_index'))


@bp.route('/kb/seed', methods=['POST'])
@login_required
@admin_required
def kb_seed():
    """Seed the knowledge base with runbook content."""
    from app.models import KnowledgeArticle
    if KnowledgeArticle.query.count() > 0:
        flash('Knowledge base already has articles — seed skipped.', 'warning')
        return redirect(url_for('admin.kb_index'))

    articles = [
        # ── Getting Started ──
        dict(category='Getting Started', pinned=True, title='How to Log In',
             content='''<p>Open a browser and go to <strong>rufflife.app</strong>. Enter your email address and password and click Login. You will land on the Admin Dashboard.</p>
<p>If you cannot log in, contact Frances. See the article <em>How to Reset a Customer Password</em> if a customer needs a reset.</p>
<h3>Admin Navigation</h3>
<ul>
<li><strong>Operations</strong> — Daycare Dashboard, Boarding Dashboard, Service Blocks, Report Cards</li>
<li><strong>Reports</strong> — Revenue, attendance, and service summaries</li>
<li><strong>Inbox</strong> — SMS messages from customers (red badge = unread)</li>
<li><strong>Vaccinations</strong> — Pets with expiring records</li>
<li><strong>KB</strong> — This knowledge base</li>
<li><strong>User avatar</strong> — Admin Dashboard and Logout</li>
</ul>
<p><strong>Tip:</strong> Bookmark <strong>rufflife.app/kiosk</strong> on the front-desk tablet for customer self check-in and check-out. No login required.</p>'''),

        dict(category='Getting Started', pinned=False, title='Morning Opening Checklist',
             content='''<p>Complete these steps each morning before the first drop-off.</p>
<ol>
<li>Log in to rufflife.app</li>
<li>Check the <strong>Inbox</strong> for any overnight customer messages — reply to urgent ones.</li>
<li>Open the <strong>Daycare Dashboard</strong> — confirm today\'s expected attendees.</li>
<li>Open the <strong>Boarding Dashboard</strong> — confirm any check-ins or check-outs scheduled for today.</li>
<li>Check <strong>Vaccinations</strong> for any pets expiring today or this week.</li>
<li>Make sure the kiosk tablet is charged and rufflife.app/kiosk is open and ready.</li>
</ol>'''),

        # ── Daycare ──
        dict(category='Daycare', pinned=False, title='Daycare Schedule & Hours',
             content='''<h3>Operating Days & Hours</h3>
<ul>
<li>Daycare operates <strong>Monday through Thursday</strong></li>
<li><strong>Fridays</strong> are reserved for trial days for new students only</li>
<li>Operating hours: <strong>7:00 AM to 3:30 PM</strong></li>
</ul>
<h3>Pickup Policy</h3>
<ul>
<li>Standard pickup: <strong>3:30 PM</strong></li>
<li>Late pickup boarding block: <strong>3:30 PM – 5:00 PM</strong></li>
<li>Pets not picked up by 3:30 PM transition to boarding. Notify the owner via the SMS Inbox.</li>
</ul>'''),

        dict(category='Daycare', pinned=False, title='How to Check In a Daycare Pet (Manual)',
             content='''<p>Use this if the kiosk is unavailable or a customer needs help checking in.</p>
<ol>
<li>Go to <strong>Operations → Daycare Dashboard</strong></li>
<li>Click <strong>Check In</strong> next to the pet\'s name</li>
<li>Confirm the check-in time is correct</li>
</ol>
<h3>If the Kiosk Says Pet Not Found</h3>
<ol>
<li>Verify the owner is spelling their last name exactly as it appears in the system</li>
<li>Check the customer record for typos in the pet name</li>
<li>Verify the enrollment is marked <strong>Active</strong> on the customer profile</li>
<li>If not enrolled, contact Frances before proceeding</li>
</ol>'''),

        dict(category='Daycare', pinned=False, title='End of Day Daycare Checklist',
             content='''<p>Complete these steps before 3:00 PM each daycare day.</p>
<ol>
<li>Go to <strong>Operations → Report Cards</strong></li>
<li>Write a report card for every pet in the Daycare section showing <strong>Pending</strong></li>
<li>Include a photo if possible. Make sure <strong>Send SMS</strong> is ticked</li>
<li>Click <strong>Send Report Card</strong> for each pet — confirm all show green Sent badges</li>
<li>At 3:30 PM — begin checkout. Pets not collected by 3:30 PM transition to boarding</li>
<li>For any late pickup pets — send a quick SMS from the Inbox notifying the owner</li>
<li>Collect payment via JIM and log it on the customer\'s profile</li>
</ol>'''),

        # ── Boarding ──
        dict(category='Boarding', pinned=False, title='How to Check In a Boarding Guest',
             content='''<ol>
<li>Look up the customer at <strong>rufflife.app/admin/customers</strong></li>
<li>Open their profile and click <strong>View</strong> next to the pet</li>
<li>Verify all vaccinations are current (green badges). If any are expired — do not admit.</li>
<li>Go to <strong>Operations → Boarding Dashboard</strong> and find the reservation</li>
<li>Confirm status is <strong>Confirmed</strong>. If Pending, click Confirm first</li>
<li>Click <strong>Check In</strong> to record arrival</li>
<li>Note any feeding instructions, medications, or special requirements</li>
</ol>
<p><strong>⚠️ Do not admit pets with expired vaccinations. Contact Frances if a customer disputes this.</strong></p>'''),

        dict(category='Boarding', pinned=False, title='How to Check Out a Boarding Guest',
             content='''<ol>
<li>Go to <strong>Operations → Boarding Dashboard</strong></li>
<li>Find the pet in the active boarding list and click <strong>Check Out</strong></li>
<li>Provide the owner with a verbal summary of their pet\'s stay</li>
<li>Collect payment via JIM</li>
<li>Log the payment on the customer\'s profile under <strong>Payment History → + Add Payment</strong></li>
</ol>'''),

        dict(category='Boarding', pinned=False, title='How to Confirm or Cancel an Appointment',
             content='''<ol>
<li>Go to <strong>Admin Dashboard → Appointments</strong></li>
<li>Find the pending appointment</li>
<li>Click <strong>Confirm</strong> — the customer automatically receives a confirmation SMS</li>
<li>To cancel, click <strong>Cancel</strong> — the customer receives a cancellation SMS</li>
</ol>
<p><strong>Always confirm or cancel appointments within 24 hours of the request.</strong></p>'''),

        # ── Customers ──
        dict(category='Customers', pinned=False, title='How to Find and Edit a Customer',
             content='''<h3>Finding a Customer</h3>
<ol>
<li>Go to <strong>rufflife.app/admin/customers</strong></li>
<li>Use Ctrl+F to search by name, or scroll the list</li>
<li>Click <strong>View</strong> to open their profile</li>
</ol>
<h3>Editing a Customer</h3>
<ol>
<li>Open the customer profile</li>
<li>Click the <strong>Edit</strong> button in the Customer Info card header</li>
<li>Update the relevant fields and click <strong>Save Changes</strong></li>
</ol>
<p><strong>Note:</strong> Phone numbers must be in standard format (e.g. 9125551234) for SMS to work correctly.</p>'''),

        dict(category='Customers', pinned=False, title='How to Reset a Customer Password',
             content='''<ol>
<li>Open the customer profile</li>
<li>Click the <strong>Edit</strong> button in the Customer Info card header</li>
<li>In the modal footer, click <strong>Reset Password</strong> (yellow button)</li>
<li>Type a temporary password — minimum 6 characters</li>
<li>Click <strong>Reset Password</strong> to confirm</li>
<li><strong>Call the customer</strong> to share their temporary password — never send it via SMS or email</li>
<li>Advise them to update their password after logging in</li>
</ol>'''),

        dict(category='Customers', pinned=False, title='How to View Pet Records and Vaccinations',
             content='''<ol>
<li>Open the customer profile</li>
<li>Scroll to the <strong>Pets</strong> section</li>
<li>Click <strong>View</strong> next to the pet to open the pet detail page</li>
<li>Vaccination Records are shown with color-coded status badges:
  <ul>
    <li>🟢 <strong>Green</strong> — Current</li>
    <li>🟡 <strong>Yellow</strong> — Expiring within 30 days</li>
    <li>🔴 <strong>Red</strong> — Expiring within 7 days or expired</li>
  </ul>
</li>
</ol>'''),

        # ── SMS & Messaging ──
        dict(category='SMS & Messaging', pinned=True, title='⚠️ IMPORTANT — Always Reply Through the App',
             content='''<p>When a customer replies to a Ruff Life SMS, Ashley and Frances both receive a forwarded alert on their personal phones. <strong>This forwarding is for visibility only.</strong></p>
<h3>🚫 Do NOT reply from your personal phone</h3>
<p>The forwarded message comes from the Twilio system number, not the customer directly. If you reply from your personal phone:</p>
<ul>
<li>Your reply will NOT reach the customer via the Ruff Life number</li>
<li>No record will be kept in the app</li>
<li>The customer will receive a message from an unknown number</li>
</ul>
<h3>✅ Always reply from the Inbox</h3>
<ol>
<li>Go to <strong>rufflife.app/admin/inbox</strong></li>
<li>Find the customer conversation</li>
<li>Type your reply and click <strong>Send</strong></li>
</ol>'''),

        dict(category='SMS & Messaging', pinned=False, title='How to Reply to a Customer SMS',
             content='''<ol>
<li>Click <strong>Inbox</strong> in the top navigation bar</li>
<li>The red badge shows how many unread messages are waiting</li>
<li>Click the yellow <strong>Reply</strong> button or the customer\'s name</li>
<li>The left panel shows customer details, pets, and emergency contact</li>
<li>Type your message in the reply box and click <strong>Send</strong></li>
</ol>
<p>All replies are logged and visible to all admin staff.</p>'''),

        dict(category='SMS & Messaging', pinned=False, title='How to Send a Broadcast SMS',
             content='''<p>A broadcast sends the same SMS to all members of a selected group at once.</p>
<ol>
<li>Click <strong>Inbox</strong> in the top navigation bar</li>
<li>Click the yellow <strong>Broadcast SMS</strong> button in the top right</li>
<li>Select your audience:
  <ul>
    <li><strong>All Opted-In Customers</strong> — everyone with SMS enabled</li>
    <li><strong>Active Daycare Enrollments</strong> — daycare pet owners</li>
    <li><strong>Current Boarding Guests</strong> — owners of pets currently boarding</li>
  </ul>
</li>
<li>Type your message (keep under 160 characters if possible)</li>
<li>Click <strong>Preview Broadcast</strong> — review the full recipient list</li>
<li>Click <strong>Send</strong> to confirm — messages cannot be undone</li>
</ol>'''),

        # ── Report Cards ──
        dict(category='Report Cards', pinned=False, title='How to Send a Daycare Report Card',
             content='''<ol>
<li>Go to <strong>Operations → Report Cards</strong></li>
<li>Find the pet in the <strong>Daycare</strong> section showing <strong>Pending</strong></li>
<li>Click <strong>Write Card</strong></li>
<li>Select: <strong>Mood</strong>, <strong>Energy Level</strong>, <strong>Played Well With Others</strong>, <strong>Stayed Hydrated</strong></li>
<li>Optionally upload a photo and add a staff note</li>
<li>Make sure <strong>Send SMS</strong> is ticked</li>
<li>Click <strong>Send Report Card</strong></li>
</ol>
<p>The owner receives an SMS with a clickable link to view the card. No login required.</p>
<p><strong>Best practice:</strong> Aim to send all daycare cards before 3:00 PM so owners have them before pickup.</p>'''),

        dict(category='Report Cards', pinned=False, title='How to Send a Boarding Report Card',
             content='''<p>Boarding cards include more detail than daycare cards — fill these out once per day for each boarding guest.</p>
<ol>
<li>Go to <strong>Operations → Report Cards</strong></li>
<li>Find the pet in the <strong>Boarding</strong> section</li>
<li>Click <strong>Write Card</strong></li>
<li>Complete all fields: Mood, Energy, Played Well, Hydrated, <strong>Appetite</strong>, <strong>Sleep</strong>, <strong>Temperament</strong>, <strong>Medications Given</strong>, <strong>Bathroom Habits</strong></li>
<li>Add a photo and a personal staff note — boarding owners especially appreciate these</li>
<li>Click <strong>Send Report Card</strong></li>
</ol>
<p><strong>Best practice:</strong> Send boarding report cards around midday.</p>'''),

        # ── Vaccinations ──
        dict(category='Vaccinations', pinned=False, title='How to Update an Expiring Vaccine Record',
             content='''<ol>
<li>Receive the updated vaccination certificate from the customer</li>
<li>Go to <strong>rufflife.app/admin/customers</strong> and open the customer\'s profile</li>
<li>Click <strong>View</strong> next to the pet</li>
<li>Find the expired or expiring record in the <strong>Vaccination Records</strong> section</li>
<li>Click the <strong>pencil icon</strong> on the record</li>
<li>Update the <strong>Date Given</strong> and <strong>Expiration Date</strong> from the certificate</li>
<li>Add the vet name and clinic if shown on the certificate</li>
<li>Click <strong>Save Changes</strong> — the badge will update to green</li>
</ol>'''),

        dict(category='Vaccinations', pinned=False, title='Vaccination Expiration Alerts',
             content='''<p>The system checks for expiring vaccinations daily at <strong>8:00 AM</strong> and sends SMS alerts to staff and pet owners automatically.</p>
<h3>To run a manual check:</h3>
<ol>
<li>Click <strong>Vaccinations</strong> in the top navigation bar</li>
<li>Review the report — red rows expire within 7 days, yellow within 30 days</li>
<li>Click <strong>Run Check Now</strong> to send alerts immediately</li>
</ol>
<h3>Required Vaccinations</h3>
<ul>
<li>Rabies</li>
<li>DHPP (Distemper/Parvo)</li>
<li>Bordetella (Kennel Cough)</li>
</ul>
<p><strong>Do not admit pets with expired vaccinations.</strong></p>'''),

        # ── Payments ──
        dict(category='Payments', pinned=False, title='How to Log a Payment',
             content='''<ol>
<li>Collect payment via <strong>JIM</strong> (tap to pay on your phone)</li>
<li>Open the customer profile at <strong>rufflife.app/admin/customers</strong></li>
<li>Scroll to <strong>Payment History</strong> and click <strong>+ Add Payment</strong></li>
<li>Enter the amount, service type, and date</li>
<li>Click <strong>Save</strong></li>
</ol>
<p><strong>Always log the payment immediately after collecting it.</strong> This is the source of truth for all revenue reports.</p>'''),

        # ── Troubleshooting ──
        dict(category='Troubleshooting', pinned=False, title='Kiosk Says Pet Not Found',
             content='''<ol>
<li>Ask the owner to confirm they are spelling their <strong>last name</strong> exactly as it appears in the system</li>
<li>Check the customer record for typos in the pet name</li>
<li>Verify the daycare enrollment is marked <strong>Active</strong> on the customer profile</li>
<li>If the enrollment is inactive or missing, contact Frances</li>
</ol>'''),

        dict(category='Troubleshooting', pinned=False, title='Customer Not Receiving SMS Messages',
             content='''<ol>
<li>Check that the customer has a <strong>phone number</strong> on file in their profile</li>
<li>Automated messages require <strong>SMS opt-in</strong> — check the customer profile. Staff-initiated messages (inbox replies, report cards) send regardless of opt-in</li>
<li>Check the Twilio account balance — messages will fail if the account is out of funds</li>
<li>If messages are still failing after the above, contact Frances</li>
</ol>'''),

        dict(category='Troubleshooting', pinned=False, title='App Is Down or Showing Errors',
             content='''<ol>
<li>Note the <strong>error message</strong> and the <strong>page URL</strong></li>
<li>Try a hard refresh: <strong>Ctrl + Shift + R</strong></li>
<li>If the issue persists, contact Frances immediately with the error details</li>
</ol>'''),

        dict(category='Troubleshooting', pinned=False, title='Received Forwarded SMS But Cannot Find the Message',
             content='''<p>The forwarded alert is a notification only — the customer texted the Ruff Life number, not your personal number.</p>
<ol>
<li>Go to <strong>rufflife.app/admin/inbox</strong> to view and reply</li>
<li>If the customer appears under <strong>Unknown Senders</strong>, their phone number may not match their account — check and update their profile</li>
</ol>
<p><strong>Remember:</strong> Never reply from your personal phone. Always use the Inbox.</p>'''),

        # ── Boarding request workflow ──
        dict(category='Boarding', pinned=False, title='How to Review and Approve a Boarding Request',
             content='''<p>When a customer books a boarding appointment through the customer portal, it lands in the <strong>Pending Boarding Requests</strong> section at the top of the Boarding Dashboard for staff to review before a reservation is created.</p>

<h3>Reviewing a Request</h3>
<ol>
<li>Go to <strong>Operations → Boarding Dashboard</strong></li>
<li>Check the <strong>Pending Boarding Requests</strong> section at the top — a yellow banner with a count badge appears when requests are waiting</li>
<li>The table shows the pet name, owner, requested date, and owner phone number</li>
</ol>

<h3>Approving a Request</h3>
<ol>
<li>Click the green <strong>Approve</strong> button next to the request</li>
<li>A modal opens pre-filled with the customer\'s requested check-in date</li>
<li>Confirm or adjust the <strong>Check-In Date</strong> and <strong>Check-In Time</strong></li>
<li>Set the <strong>Check-Out Date</strong> and <strong>Check-Out Time</strong></li>
<li>Add any special notes — feeding instructions, medications, etc.</li>
<li>Click <strong>Approve &amp; Create Reservation</strong></li>
</ol>
<p>On approval, a boarding reservation is created automatically and the customer receives a confirmation SMS immediately.</p>

<h3>Rejecting a Request</h3>
<ol>
<li>Click the red <strong>Reject</strong> button next to the request</li>
<li>Optionally enter a reason (e.g. "Fully booked for those dates") — this is included in the SMS to the customer</li>
<li>Click <strong>Reject Request</strong></li>
</ol>
<p>The customer receives a cancellation SMS with the reason if one was provided.</p>

<h3>Boarding Calendar</h3>
<p>Below the pending requests section, a 2-month calendar shows blue circles on days when boarding guests are staying. Hover over a blue date to see which pets are checked in on that day. Use this to check availability before approving date ranges.</p>

<p><strong>Note:</strong> Always check vaccination records are current before approving a boarding request — open the customer profile and click View next to the pet to verify.</p>'''),

        # ── SMS reference article ──
        dict(category='SMS & Messaging', pinned=False, title='Complete Guide — Which Events Send SMS to Customers',
             content='''<p>This article lists every event in the app that triggers an automatic SMS to a customer, and which events require staff action to send.</p>

<h3>Automatic SMS — No Staff Action Required</h3>
<p>These messages send automatically when the event occurs:</p>

<table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;text-align:left;">Event</th>
<th style="padding:8px 12px;text-align:left;">Message Sent</th>
<th style="padding:8px 12px;text-align:left;">Requires Opt-In?</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Customer registers &amp; opts in to SMS</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Opt-in confirmation + Welcome message</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment confirmed (staff approves)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Confirmation with pet name, service, date, and time</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment cancelled (staff cancels)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Cancellation notice with optional reason</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Boarding request approved</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Confirmation SMS with dates</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Boarding request rejected</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Cancellation SMS with optional reason</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment reminder (daily at 8 AM)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">24-hour reminder for next day\'s appointments</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare check-in (kiosk or admin)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Check-in alert with time</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare check-out (kiosk or admin)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Check-out alert with time</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare waitlist form submitted</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Waitlist confirmation with selected days</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">No — sent to all submissions</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Vaccination expiring (daily at 8 AM)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Expiration alert with vaccine name and date</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Customer replies to any SMS</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Forwarded alert to Ashley &amp; Frances (not to customer)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">N/A</td>
</tr>
</tbody>
</table>

<h3>Staff-Initiated SMS — Requires Staff Action</h3>
<p>These messages only send when a staff member explicitly triggers them:</p>

<table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:8px;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;text-align:left;">Action</th>
<th style="padding:8px 12px;text-align:left;">How to Send</th>
<th style="padding:8px 12px;text-align:left;">Bypasses Opt-In?</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Report card sent</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Operations → Report Cards → Send Report Card</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — always sends</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Incident notification</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Check "Notify Owner" when logging an incident</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — always sends</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Direct inbox reply</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Inbox → open conversation → type and Send</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — always sends</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Broadcast SMS</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Inbox → Broadcast SMS → select audience → Preview → Send</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">No — only opted-in customers</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Vaccination alert (manual)</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Vaccinations → Run Check Now</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — always sends</td>
</tr>
</tbody>
</table>

<h3>SMS Opt-In Explained</h3>
<p>Customers opt in to SMS during registration by checking the consent box. Staff can view and update a customer\'s opt-in status from their profile (Edit button) or from the left panel in any inbox conversation.</p>
<p><strong>Automated messages</strong> (confirmations, reminders, check-in/out alerts) only send to opted-in customers.</p>
<p><strong>Staff-initiated messages</strong> (inbox replies, report cards, incidents) send regardless of opt-in status — these are considered direct service communications.</p>'''),

        # ── Satisfaction Surveys ──
        dict(category='Getting Started', pinned=False, title='Customer Satisfaction Surveys — Overview',
             content='''<p>Ruff Life Retreat automatically collects customer feedback through short satisfaction surveys sent via SMS. Surveys help identify happy customers, catch issues early, and track service quality over time.</p>

<h3>How Surveys Are Triggered</h3>
<p>Surveys fire automatically in two situations, and can also be sent manually at any time:</p>

<table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;">Trigger</th>
<th style="padding:8px 12px;">When It Fires</th>
<th style="padding:8px 12px;">Automated?</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Boarding checkout</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">When staff marks a boarding reservation as completed</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — automatic</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare milestone</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">After every 5th daycare visit for a customer</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — automatic</td>
</tr>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Weekly unsurveyed batch</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Every Sunday — sends to customers not surveyed in 90+ days</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Yes — scheduled</td>
</tr>
<tr>
<td style="padding:8px 12px;">Manual send</td>
<td style="padding:8px 12px;">Staff clicks Send Survey on a customer profile</td>
<td style="padding:8px 12px;">No — staff action</td>
</tr>
</tbody>
</table>

<h3>What the Customer Receives</h3>
<p>The customer gets an SMS: <em>"Hi Sarah! How was your recent Boarding experience at Ruff Life Retreat? We'd love your feedback: https://rufflife.app/survey/[link]"</em></p>
<p>The link opens a mobile-friendly form with four questions — no login required. After submitting, they see a thank you page.</p>

<h3>What Staff Sees</h3>
<p>Go to <strong>Operations → Satisfaction</strong> to view the full dashboard including average ratings, response history, low-rating alerts, and customers due for follow-up.</p>'''),

        dict(category='Getting Started', pinned=False, title='How to View and Act on Survey Results',
             content='''<h3>Accessing the Dashboard</h3>
<ol>
<li>Click <strong>Operations</strong> in the top navigation bar</li>
<li>Select <strong>Satisfaction</strong> from the dropdown</li>
</ol>

<h3>Dashboard Sections</h3>
<ul>
<li><strong>Stats row</strong> — Overall rating, Communication rating, Net Promoter Score, and total responses at a glance</li>
<li><strong>Rating Breakdown</strong> — Bar chart showing how many 1, 2, 3, 4, and 5 star ratings you have received</li>
<li><strong>By Service</strong> — Average rating broken down by Boarding, Daycare, Grooming</li>
<li><strong>Low Rating Alerts</strong> — Any 1 or 2 star responses appear here in red for immediate follow-up</li>
<li><strong>Recent Responses</strong> — All submitted surveys with ratings, recommendation status, and customer comments</li>
<li><strong>Not Surveyed in 90+ Days</strong> — Customers overdue for follow-up with a quick Send button</li>
</ul>

<h3>Following Up on Low Ratings</h3>
<ol>
<li>Open the low rating alert in the Satisfaction dashboard</li>
<li>Click <strong>View Customer</strong> to open their profile</li>
<li>Contact the customer directly by phone — do not respond via SMS for complaints</li>
<li>Discuss what happened and how you can make it right</li>
<li>Frances should handle all 1-star follow-up calls personally</li>
</ol>

<h3>Manually Sending a Survey</h3>
<ol>
<li>Open the customer profile at rufflife.app/admin/customers</li>
<li>Click the yellow <strong>Survey</strong> button in the Customer Info card header</li>
<li>Select the service type (Boarding, Daycare, Grooming, or General)</li>
<li>Click <strong>Send Survey</strong></li>
</ol>'''),

        # ── Automated Schedules ──
        dict(category='Getting Started', pinned=True, title='Complete Guide — What Runs Automatically',
             content='''<p>This article documents every automated process in the Ruff Life Retreat app — what runs, when it runs, and what it does. No staff action is needed for any of these unless noted.</p>

<h3>Daily Scheduled Tasks (Windows Task Scheduler)</h3>
<p>These run every day via Windows Task Scheduler on the production server:</p>

<table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;">Task</th>
<th style="padding:8px 12px;">Time</th>
<th style="padding:8px 12px;">What It Does</th>
<th style="padding:8px 12px;">Log File</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Vaccination Alerts</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">8:00 AM daily</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Checks all vaccination records. Sends SMS to staff and pet owners for any expiring within 7 or 30 days.</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">vaccination_alerts.log</td>
</tr>
<tr>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment Reminders</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">8:00 AM daily</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Sends a 24-hour reminder SMS to customers with appointments the following day.</td>
<td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">appointment_reminders.log</td>
</tr>
</tbody>
</table>

<h3>Weekly Scheduled Task</h3>
<table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:8px;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;">Task</th>
<th style="padding:8px 12px;">Time</th>
<th style="padding:8px 12px;">What It Does</th>
<th style="padding:8px 12px;">Log File</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;">
<td style="padding:8px 12px;">Survey Follow-Up</td>
<td style="padding:8px 12px;">Sunday 10:00 AM</td>
<td style="padding:8px 12px;">Sends satisfaction surveys to all customers who have not been surveyed in the past 90 days and have a phone number on file.</td>
<td style="padding:8px 12px;">survey_batch.log</td>
</tr>
</tbody>
</table>

<h3>Event-Driven Automations (No Schedule Needed)</h3>
<p>These fire automatically when a specific action occurs in the app:</p>

<table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:8px;">
<thead>
<tr style="background:#1a1a2e;color:white;">
<th style="padding:8px 12px;">Event</th>
<th style="padding:8px 12px;">Automatic Action</th>
</tr>
</thead>
<tbody>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Customer registers</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Welcome email + welcome SMS (if opted in)</td></tr>
<tr><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment confirmed</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Confirmation SMS to customer</td></tr>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Appointment cancelled</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Cancellation SMS to customer</td></tr>
<tr><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Boarding request approved</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Confirmation SMS + reservation created</td></tr>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Boarding checkout completed</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Satisfaction survey SMS sent to owner</td></tr>
<tr><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare check-in (kiosk)</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Check-in SMS to owner</td></tr>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Daycare check-out (kiosk)</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Check-out SMS + milestone survey check</td></tr>
<tr><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Every 5th daycare visit</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Satisfaction survey SMS sent to owner</td></tr>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Waitlist form submitted</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Waitlist confirmation email + SMS</td></tr>
<tr><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Incident logged (notify on)</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Incident notification SMS to owner</td></tr>
<tr style="background:#f8f9fa;"><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Customer replies to SMS</td><td style="padding:8px 12px;border-bottom:1px solid #dee2e6;">Forwarded alert to Ashley &amp; Frances</td></tr>
<tr><td style="padding:8px 12px;">Report card sent</td><td style="padding:8px 12px;">SMS with link to customer (staff-triggered)</td></tr>
</tbody>
</table>

<h3>Checking Scheduled Task Health</h3>
<p>To verify the daily tasks are running correctly, check the log files at:</p>
<ul>
<li><code>C:/RuffLifeRetreat/logs/vaccination_alerts.log</code></li>
<li><code>C:/RuffLifeRetreat/logs/appointment_reminders.log</code></li>
<li><code>C:/RuffLifeRetreat/logs/survey_batch.log</code></li>
</ul>
<p>Or open <strong>Windows Task Scheduler</strong> and check the Last Run Time and Last Run Result for each task. A result of 0 means success.</p>
<p>If a scheduled task hasn\'t run or shows an error, contact Frances.</p>'''),
    ]

    for a in articles:
        db.session.add(KnowledgeArticle(
            title      = a['title'],
            category   = a['category'],
            content    = a['content'],
            pinned     = a.get('pinned', False),
            created_by = current_user.id
        ))
    db.session.commit()
    flash(f'Knowledge base seeded with {len(articles)} articles!', 'success')
    return redirect(url_for('admin.kb_index'))


# ============================================================
# BOARDING APPOINTMENT APPROVAL
# ============================================================

@bp.route('/boarding/approve/<int:appt_id>', methods=['POST'])
@login_required
@admin_required
def approve_boarding_request(appt_id):
    """
    Approve a pending boarding appointment request.
    Creates a Boarding record and confirms the appointment.
    """
    from app.models import Appointment
    from app.sms_service import send_appointment_confirmed_sms

    appt = Appointment.query.get_or_404(appt_id)

    # Get check-in/out dates and times from form (staff fills these in on approval)
    check_in_date_str  = request.form.get('check_in_date')
    check_in_time      = request.form.get('check_in_time', '08:00')
    check_out_date_str = request.form.get('check_out_date')
    check_out_time     = request.form.get('check_out_time', '17:00')
    special_notes      = request.form.get('special_notes', '')
    kennel_number      = request.form.get('kennel_number', '').strip() or None
    kennel_type        = request.form.get('kennel_type', 'kennel')

    if not check_in_date_str or not check_out_date_str:
        flash('Check-in and check-out dates are required to approve.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    try:
        check_in_date  = datetime.strptime(check_in_date_str, '%Y-%m-%d').date()
        check_out_date = datetime.strptime(check_out_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Invalid date format.', 'danger')
        return redirect(url_for('admin.boarding_dashboard'))

    # Conflict check — prevent double-booking the same pet
    conflict = _check_boarding_conflict(appt.pet_id, check_in_date, check_out_date)
    if conflict:
        if appt.needs_reapproval:
            # Customer edited an existing confirmed booking — silently cancel the
            # old boarding so the updated one can be created without a cancel SMS.
            conflict.status = 'cancelled'
            db.session.flush()
        else:
            flash(
                f'{appt.pet.name} already has an active boarding reservation from '
                f'{conflict.check_in_date.strftime("%b %d")} to '
                f'{conflict.check_out_date.strftime("%b %d, %Y")}. '
                f'Adjust the dates or complete the existing reservation before approving.',
                'danger'
            )
            return redirect(url_for('admin.boarding_dashboard'))

    # Capacity override warning — check every date in the stay range
    from app.models import Boarding as _BoardingModel
    from datetime import timedelta as _td
    _warn_dates = []
    _d = check_in_date
    while _d <= check_out_date:
        _ov = _capacity_override_for_date(_d)
        if _ov:
            _booked_on_date = _BoardingModel.query.filter(
                _BoardingModel.status == 'active',
                _BoardingModel.check_in_date  <= _d,
                _BoardingModel.check_out_date >= _d,
            ).count()
            if _booked_on_date >= _ov.max_capacity:
                _warn_dates.append(
                    f"{_d.strftime('%b %d')} (cap {_ov.max_capacity}, "
                    f"currently {_booked_on_date})"
                )
        _d += _td(days=1)
    if _warn_dates:
        flash(
            'Capacity warning: the following dates are at or over the set limit — '
            + ', '.join(_warn_dates)
            + '. Reservation was approved anyway.',
            'warning'
        )

    # Copy add-ons from the appointment's notes into special_notes so they
    # live with THIS boarding record (prevents carry-over to future stays).
    appt_addons, _ = _parse_addons_from_notes(appt.notes or '', structured_only=True)
    if appt_addons and 'Add-ons:' not in (special_notes or ''):
        addon_line = 'Add-ons: ' + ', '.join(appt_addons)
        special_notes = ((special_notes or '').rstrip() + '\n' + addon_line).lstrip('\n')

    # Create Boarding record
    booking = Boarding(
        pet_id          = appt.pet_id,
        user_id         = appt.user_id,
        check_in_date   = check_in_date,
        check_in_time   = check_in_time,
        check_out_date  = check_out_date,
        check_out_time  = check_out_time,
        special_notes   = special_notes or None,
        kennel_number   = kennel_number,
        kennel_type     = kennel_type,
        status          = 'active',
        booking_number  = _next_board_number()
    )
    db.session.add(booking)

    # Confirm the appointment and clear any re-approval flag
    appt.status = 'confirmed'
    appt.needs_reapproval = False
    db.session.commit()

    # Notify customer via SMS — direct Twilio call bypasses opt-in check
    try:
        from app.sms_service import _normalize_phone
        from app.models import SmsMessage
        from twilio.rest import Client
        owner       = appt.user
        to_e164     = _normalize_phone(owner.phone) if owner and owner.phone else None
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        if to_e164:
            def _fmt_t(t):
                try:
                    from datetime import datetime as _dt
                    return _dt.strptime(str(t)[:5], '%H:%M').strftime('%I:%M %p').lstrip('0')
                except Exception:
                    return str(t)
            if appt.needs_reapproval:
                body = (
                    f"Hi {owner.first_name}, your boarding reservation for "
                    f"{appt.pet.name} has been updated. "
                    f"Ref: {booking.booking_number}. "
                    f"Check-in: {check_in_date.strftime('%a, %b %d')} at {_fmt_t(check_in_time)}. "
                    f"Check-out: {check_out_date.strftime('%a, %b %d')} at {_fmt_t(check_out_time)}. "
                    f"Questions? Reply to this message. \u2014 Ruff Life Retreat"
                )
            else:
                body = (
                    f"\u2705 Great news, {owner.first_name}! Your boarding request for "
                    f"{appt.pet.name} has been approved. "
                    f"Ref: {booking.booking_number}. "
                    f"Check-in: {check_in_date.strftime('%a, %b %d')} at {_fmt_t(check_in_time)}. "
                    f"Check-out: {check_out_date.strftime('%a, %b %d')} at {_fmt_t(check_out_time)}. "
                    f"Questions? Reply to this message. \u2014 Ruff Life Retreat"
                )
            client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                             current_app.config.get('TWILIO_AUTH_TOKEN'))
            message = client.messages.create(body=body, from_=from_number, to=to_e164)
            log = SmsMessage(user_id=owner.id, direction='outbound',
                             from_number=from_number, to_number=to_e164,
                             body=body, twilio_sid=message.sid, is_read=True)
            db.session.add(log)
            db.session.commit()
    except Exception as e:
        current_app.logger.error(f'SMS failed on boarding approval: {e}')

    try:
        from app.audit_service import audit
        audit('boarding.approved', 'boarding', booking.id, appt.pet.name,
              f'Boarding request approved for {appt.pet.name} ({check_in_date} to {check_out_date}) by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    if appt.needs_reapproval:
        flash(f'Boarding reservation for {appt.pet.name} updated and customer notified.', 'success')
    else:
        flash(f'Boarding request for {appt.pet.name} approved! Reservation created.', 'success')
    return redirect(url_for('admin.boarding_dashboard'))


def _kennel_dt(d, time_str, default_hour=12):
    """Combine a date and 'HH:MM' string into a datetime; fallback to default_hour."""
    from datetime import datetime
    try:
        h, m = (time_str or '').split(':')
        return datetime(d.year, d.month, d.day, int(h), int(m))
    except Exception:
        return datetime(d.year, d.month, d.day, default_hour, 0)


def _kennel_conflicts(kennel_type, kennel_number,
                      check_in_date, check_out_date,
                      check_in_time, check_out_time,
                      exclude_id=None):
    """
    Return active Boarding records that time-overlap with the given kennel + datetime window.
    Uses strict datetime comparison so same-day checkout before check-in is NOT a conflict.
    Default assumption when times are missing: check-in = noon, check-out = noon.
    """
    from app.models import Boarding
    new_in  = _kennel_dt(check_in_date,  check_in_time,  12)
    new_out = _kennel_dt(check_out_date, check_out_time, 12)

    candidates = Boarding.query.filter(
        Boarding.status        == 'active',
        Boarding.kennel_type   == kennel_type,
        Boarding.kennel_number == kennel_number,
        Boarding.check_in_date  <= check_out_date,
        Boarding.check_out_date >= check_in_date,
    )
    if exclude_id:
        candidates = candidates.filter(Boarding.id != exclude_id)

    conflicts = []
    for b in candidates.all():
        b_in  = _kennel_dt(b.check_in_date,  b.check_in_time,  12)
        b_out = _kennel_dt(b.check_out_date, b.check_out_time, 12)
        # True overlap: new window starts before existing ends AND ends after existing starts
        if new_in < b_out and new_out > b_in:
            conflicts.append(b)
    return conflicts


@bp.route('/boarding/kennel-slots')
@login_required
@admin_required
def kennel_slots():
    """
    AJAX: return all active kennel slots with occupancy status for a date range.
    Query params: check_in, check_out (ISO dates), check_in_time, check_out_time (HH:MM),
                  exclude (booking_id to omit).
    Response groups by type: { suites: [...], kennels: [...] }
    Each entry: { id, kennel_number, available, occupants: [pet_name, ...] }
    Occupancy uses time-aware overlap when times are provided.
    """
    from app.models import KennelSlot, Boarding
    from datetime import date as _date

    try:
        check_in  = _date.fromisoformat(request.args.get('check_in',  ''))
        check_out = _date.fromisoformat(request.args.get('check_out', ''))
        has_dates = True
    except (ValueError, TypeError):
        has_dates = False

    check_in_time  = request.args.get('check_in_time',  '').strip() or None
    check_out_time = request.args.get('check_out_time', '').strip() or None
    exclude_id     = request.args.get('exclude', type=int)

    # Build occupancy map: (kennel_type, kennel_number) -> [pet_name, ...]
    occupancy = {}
    if has_dates:
        # Broad date candidates first
        active_boardings = Boarding.query.filter(
            Boarding.status == 'active',
            Boarding.kennel_number.isnot(None),
            Boarding.check_in_date  <= check_out,
            Boarding.check_out_date >= check_in,
        ).all()
        new_in  = _kennel_dt(check_in,  check_in_time,  12)
        new_out = _kennel_dt(check_out, check_out_time, 12)
        for b in active_boardings:
            if exclude_id and b.id == exclude_id:
                continue
            b_in  = _kennel_dt(b.check_in_date,  b.check_in_time,  12)
            b_out = _kennel_dt(b.check_out_date, b.check_out_time, 12)
            # Time-aware overlap check
            if new_in < b_out and new_out > b_in:
                key = (b.kennel_type or 'kennel', b.kennel_number)
                pet_name = b.pet.name if b.pet else '—'
                occupancy.setdefault(key, []).append({
                    'name':      pet_name,
                    'check_in':  b.check_in_date.isoformat(),
                    'check_out': b.check_out_date.isoformat(),
                })

    slots = KennelSlot.query.filter_by(active=True)\
                .order_by(KennelSlot.kennel_type, KennelSlot.sort_order, KennelSlot.kennel_number)\
                .all()

    suites  = []
    kennels = []
    for s in slots:
        key = (s.kennel_type, s.kennel_number)
        occupants = occupancy.get(key, [])
        entry = {
            'id':               s.id,
            'kennel_number':    s.kennel_number,
            'notes':            s.notes or '',
            'available':        len(occupants) == 0,
            'occupants':        [o['name'] for o in occupants],   # backward compat (name strings)
            'occupant_details': occupants,                         # full objects with dates
        }
        if s.kennel_type == 'suite':
            suites.append(entry)
        else:
            kennels.append(entry)

    return {'suites': suites, 'kennels': kennels}


@bp.route('/settings/kennels')
@login_required
@admin_required
def kennel_settings():
    """Kennel/suite board page."""
    from datetime import date
    return render_template('admin/kennel_settings.html', today=date.today())


@bp.route('/boarding/kennel-board')
@login_required
@admin_required
def kennel_board():
    """
    AJAX: return all active kennel slots with full occupancy for a date.
    Each slot includes booking details (pet, owner, dates) for that day.
    """
    from app.models import KennelSlot, Boarding
    from datetime import date as _date

    try:
        d = _date.fromisoformat(request.args.get('date', ''))
    except (ValueError, TypeError):
        d = _date.today()

    slots = KennelSlot.query.filter_by(active=True) \
                .order_by(KennelSlot.sort_order, KennelSlot.kennel_number).all()

    boardings = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.kennel_number.isnot(None),
        Boarding.check_in_date  <= d,
        Boarding.check_out_date >= d,
    ).all()

    # Map (kennel_type, kennel_number) -> [booking info, ...]
    occupancy = {}
    for b in boardings:
        key = (b.kennel_type or 'kennel', b.kennel_number)
        owner = b.pet.owner if b.pet else None
        occupancy.setdefault(key, []).append({
            'booking_id':     b.id,
            'booking_number': b.booking_number or '—',
            'pet_name':       b.pet.name if b.pet else '—',
            'owner_name':     f'{owner.first_name} {owner.last_name}' if owner else '—',
            'check_in':       b.check_in_date.isoformat(),
            'check_out':      b.check_out_date.isoformat(),
            'check_in_time':  b.check_in_time  or '—',
            'check_out_time': b.check_out_time or '—',
            'staff_alert':    b.pet.staff_alert if b.pet else None,
        })

    suites  = []
    kennels = []
    for s in slots:
        key = (s.kennel_type, s.kennel_number)
        entry = {
            'id':            s.id,
            'kennel_type':   s.kennel_type,
            'kennel_number': s.kennel_number,
            'notes':         s.notes or '',
            'bookings':      occupancy.get(key, []),
        }
        if s.kennel_type == 'suite':
            suites.append(entry)
        else:
            kennels.append(entry)

    return {'date': d.isoformat(), 'suites': suites, 'kennels': kennels}


@bp.route('/settings/kennels/add', methods=['POST'])
@login_required
@admin_required
def kennel_settings_add():
    """Add a new kennel or suite slot."""
    from app.models import KennelSlot
    kennel_type   = request.form.get('kennel_type', 'kennel')
    kennel_number = request.form.get('kennel_number', '').strip()
    notes         = request.form.get('notes', '').strip() or None
    if not kennel_number:
        flash('Kennel/suite number is required.', 'danger')
        return redirect(url_for('admin.kennel_settings'))
    existing = KennelSlot.query.filter_by(
        kennel_type=kennel_type, kennel_number=kennel_number).first()
    if existing:
        existing.active = True
        existing.notes  = notes
        db.session.commit()
        flash(f'{"Suite" if kennel_type == "suite" else "Kennel"} #{kennel_number} re-activated.', 'success')
    else:
        try:
            sort_order = int(kennel_number)
        except ValueError:
            sort_order = 9999
        slot = KennelSlot(
            kennel_type=kennel_type,
            kennel_number=kennel_number,
            notes=notes,
            active=True,
            sort_order=sort_order,
        )
        db.session.add(slot)
        db.session.commit()
        flash(f'{"Suite" if kennel_type == "suite" else "Kennel"} #{kennel_number} added.', 'success')
    return redirect(url_for('admin.kennel_settings'))


@bp.route('/settings/kennels/<int:slot_id>/toggle', methods=['POST'])
@login_required
@admin_required
def kennel_settings_toggle(slot_id):
    """Toggle a kennel slot active/inactive."""
    from app.models import KennelSlot
    slot = KennelSlot.query.get_or_404(slot_id)
    slot.active = not slot.active
    db.session.commit()
    state = 'activated' if slot.active else 'deactivated'
    flash(f'{slot.display_label} {state}.', 'success')
    return redirect(url_for('admin.kennel_settings'))


@bp.route('/settings/kennels/<int:slot_id>/rename', methods=['POST'])
@login_required
@admin_required
def kennel_settings_rename(slot_id):
    """
    Rename a kennel/suite slot and update all active Boarding records that
    reference the old name — keeps the board consistent without orphaned bookings.
    Returns JSON {ok, message, affected}.
    """
    from app.models import KennelSlot, Boarding
    slot = KennelSlot.query.get_or_404(slot_id)
    new_number = (request.json or {}).get('new_number', '').strip() if request.is_json \
        else request.form.get('new_number', '').strip()

    if not new_number:
        return jsonify({'ok': False, 'error': 'A new name is required.'})
    if new_number == slot.kennel_number:
        return jsonify({'ok': False, 'error': 'Name is unchanged.'})

    # Duplicate check
    duplicate = KennelSlot.query.filter_by(
        kennel_type=slot.kennel_type, kennel_number=new_number
    ).first()
    if duplicate and duplicate.id != slot_id:
        label = 'Suite' if slot.kennel_type == 'suite' else 'Kennel'
        return jsonify({'ok': False, 'error': f'{label} #{new_number} already exists.'})

    old_number   = slot.kennel_number
    kennel_type  = slot.kennel_type

    # Update all active boarding records that reference the old slot name
    affected_boardings = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.kennel_type == kennel_type,
        Boarding.kennel_number == old_number,
    ).all()
    for b in affected_boardings:
        b.kennel_number = new_number

    # Rename the slot itself
    slot.kennel_number = new_number
    try:
        slot.sort_order = int(new_number)
    except ValueError:
        slot.sort_order = 9999

    db.session.commit()

    label = 'Suite' if kennel_type == 'suite' else 'Kennel'
    n = len(affected_boardings)
    booking_note = f' {n} active booking(s) updated automatically.' if n else ''
    return jsonify({
        'ok':      True,
        'affected': n,
        'message': f'{label} #{old_number} renamed to #{new_number}.{booking_note}',
    })


@bp.route('/settings/kennels/<int:slot_id>/rename-check')
@login_required
@admin_required
def kennel_settings_rename_check(slot_id):
    """
    AJAX pre-flight: return the count and pet names of active bookings
    currently assigned to this slot, so the UI can warn before renaming.
    """
    from app.models import KennelSlot, Boarding
    slot = KennelSlot.query.get_or_404(slot_id)
    active = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.kennel_type == slot.kennel_type,
        Boarding.kennel_number == slot.kennel_number,
    ).all()
    pets = [b.pet.name for b in active if b.pet]
    return jsonify({'count': len(active), 'pets': pets})


@bp.route('/boarding/occupied-kennels')
@login_required
@admin_required
def occupied_kennels():
    """
    AJAX: return kennels already occupied during a date range.
    Groups multiple pets sharing the same kennel into one entry.
    Query params: check_in, check_out (ISO dates), exclude (booking_id to skip).
    """
    from app.models import Boarding
    from datetime import date as _date

    try:
        check_in  = _date.fromisoformat(request.args.get('check_in',  ''))
        check_out = _date.fromisoformat(request.args.get('check_out', ''))
    except (ValueError, TypeError):
        return []

    exclude_id = request.args.get('exclude', type=int)

    boardings = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.kennel_number.isnot(None),
        Boarding.check_in_date  <= check_out,
        Boarding.check_out_date >= check_in,
    ).order_by(Boarding.kennel_type, Boarding.kennel_number).all()

    # Group by (kennel_type, kennel_number) so shared kennels appear once
    groups = {}
    for b in boardings:
        if exclude_id and b.id == exclude_id:
            continue
        key = (b.kennel_type or 'kennel', b.kennel_number)
        pet_name = b.pet.name if b.pet else '—'
        if key in groups:
            groups[key]['pet_names'].append(pet_name)
        else:
            groups[key] = {
                'kennel_type':   b.kennel_type or 'kennel',
                'kennel_number': b.kennel_number,
                'pet_names':     [pet_name],
            }

    result = []
    for (ktype, knum), g in groups.items():
        result.append({
            'kennel_type':   ktype,
            'kennel_number': knum,
            'label':         f'{"Suite" if ktype == "suite" else "Kennel"} #{knum} — {" & ".join(g["pet_names"])}',
        })

    return result


@bp.route('/boarding/<int:booking_id>/assign-kennel', methods=['POST'])
@login_required
@admin_required
def assign_kennel(booking_id):
    """Assign or update kennel/suite number on an existing boarding record."""
    from app.models import Boarding
    booking = Boarding.query.get_or_404(booking_id)
    kennel_number = request.form.get('kennel_number', '').strip() or None
    kennel_type   = request.form.get('kennel_type', 'kennel')
    return_date   = request.form.get('return_date', '').strip()

    def _back():
        if return_date:
            return redirect(url_for('admin.kennel_settings') + f'?date={return_date}')
        return redirect(url_for('admin.boarding_dashboard'))

    if not kennel_number:
        flash('Please select a kennel or suite.', 'danger')
        return _back()

    # Time-aware conflict check — block genuine overlaps unless staff explicitly confirms sharing
    confirm_share = request.form.get('confirm_share') == '1'
    if not confirm_share:
        conflicts = _kennel_conflicts(
            kennel_type, kennel_number,
            booking.check_in_date, booking.check_out_date,
            booking.check_in_time, booking.check_out_time,
            exclude_id=booking_id,
        )
        if conflicts:
            names = ', '.join(
                f'{b.pet.name} (out {b.check_out_date.strftime("%m/%d")} @ {b.check_out_time})'
                for b in conflicts
            )
            flash(
                f'Cannot assign — {kennel_type.title()} #{kennel_number} is occupied by {names}. '
                f'If these pets are sharing (bonded pair/siblings), check "Confirm sharing" and resubmit.',
                'danger'
            )
            return _back()

    booking.kennel_number = kennel_number
    booking.kennel_type   = kennel_type
    db.session.commit()
    flash(
        f'{(kennel_type or "Kennel").title()} #{kennel_number} assigned to {booking.pet.name}.',
        'success'
    )
    if return_date:
        return redirect(url_for('admin.kennel_settings') + f'?date={return_date}')
    return redirect(url_for('admin.boarding_dashboard'))


@bp.route('/boarding/reject/<int:appt_id>', methods=['POST'])
@login_required
@admin_required
def reject_boarding_request(appt_id):
    """Reject a pending boarding appointment request."""
    from app.models import Appointment
    from app.sms_service import send_appointment_cancelled_sms

    appt   = Appointment.query.get_or_404(appt_id)
    reason = request.form.get('reason', '').strip()

    appt.status = 'cancelled'
    db.session.commit()

    try:
        send_appointment_cancelled_sms(appt, reason=reason)
    except Exception as e:
        current_app.logger.error(f'SMS failed on boarding rejection: {e}')

    try:
        from app.audit_service import audit
        audit('boarding.rejected', 'appointment', appt_id, appt.pet.name,
              f'Boarding request rejected for {appt.pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Boarding request for {appt.pet.name} rejected.', 'warning')
    return redirect(url_for('admin.boarding_dashboard'))


# ============================================================
# SATISFACTION SURVEYS
# ============================================================

@bp.route('/surveys')
@login_required
@admin_required
def surveys():
    """Admin satisfaction survey dashboard."""
    from app.models import SurveyResponse
    from sqlalchemy import func

    # All completed responses
    responses = (SurveyResponse.query
        .filter(SurveyResponse.submitted_at.isnot(None))
        .order_by(SurveyResponse.submitted_at.desc())
        .all())

    # Aggregate stats
    total       = len(responses)
    avg_overall = round(sum(r.overall_rating for r in responses) / total, 1) if total else 0
    avg_comm    = round(sum(r.comm_rating for r in responses) / total, 1) if total else 0
    promoters   = sum(1 for r in responses if r.recommend == 'yes')
    detractors  = sum(1 for r in responses if r.recommend == 'no')
    nps         = round(((promoters - detractors) / total) * 100) if total else 0

    # Rating breakdown
    rating_counts = {i: sum(1 for r in responses if r.overall_rating == i) for i in range(1, 6)}

    # By service
    service_stats = {}
    for r in responses:
        svc = r.service_type or 'General'
        service_stats.setdefault(svc, {'count': 0, 'total': 0})
        service_stats[svc]['count'] += 1
        service_stats[svc]['total'] += r.overall_rating
    for svc in service_stats:
        c = service_stats[svc]['count']
        service_stats[svc]['avg'] = round(service_stats[svc]['total'] / c, 1) if c else 0

    # Pending (sent but not submitted)
    pending = (SurveyResponse.query
        .filter(SurveyResponse.submitted_at.is_(None))
        .order_by(SurveyResponse.sent_at.desc())
        .all())

    # Customers not surveyed in 90+ days
    from datetime import date, timedelta
    ninety_days_ago = datetime.now() - timedelta(days=90)
    surveyed_user_ids = {r.user_id for r in SurveyResponse.query
        .filter(SurveyResponse.sent_at >= ninety_days_ago).all()}
    unsurveyed = User.query.filter(
        User.role == 'customer',
        User.is_active == True,
        User.phone.isnot(None),
        ~User.id.in_(surveyed_user_ids)
    ).order_by(User.last_name).all()

    return render_template('admin/surveys.html',
                           responses=responses,
                           pending=pending,
                           unsurveyed=unsurveyed,
                           total=total,
                           avg_overall=avg_overall,
                           avg_comm=avg_comm,
                           nps=nps,
                           promoters=promoters,
                           detractors=detractors,
                           rating_counts=rating_counts,
                           service_stats=service_stats)


@bp.route('/surveys/send/<int:user_id>', methods=['POST'])
@login_required
@admin_required
def send_survey(user_id):
    """Manually send a satisfaction survey to a customer."""
    from app.survey_service import create_and_send_survey
    user         = User.query.get_or_404(user_id)
    service_type = request.form.get('service_type', 'General')
    success      = create_and_send_survey(user, service_type, trigger='manual')
    if success:
        flash(f'Survey sent to {user.first_name} {user.last_name}!', 'success')
    else:
        flash(f'Failed to send survey — check phone number and Twilio config.', 'danger')
    return redirect(request.referrer or url_for('admin.surveys'))


@bp.route('/surveys/customer-search')
@login_required
@admin_required
def survey_customer_search():
    """AJAX: search customers and return their most recent service type."""
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])

    from app.models import Boarding, DaycareAttendance
    matches = User.query.filter(
        User.role == 'customer',
        User.is_active == True,
        db.or_(
            User.first_name.ilike(f'%{q}%'),
            User.last_name.ilike(f'%{q}%'),
            User.phone.ilike(f'%{q}%'),
        )
    ).order_by(User.last_name).limit(8).all()

    results = []
    for u in matches:
        # Most recent boarding checkout
        last_boarding = (Boarding.query
            .filter_by(user_id=u.id)
            .filter(Boarding.status.in_(['active', 'completed']))
            .order_by(Boarding.check_out_date.desc())
            .first())
        last_b_date = last_boarding.check_out_date if last_boarding else None

        # Most recent daycare attendance via pet ownership
        pet_ids = [p.id for p in Pet.query.filter_by(user_id=u.id).all()]
        last_dc = None
        if pet_ids:
            from app.models import DaycareEnrollment as _DE
            enr_ids = [e.id for e in _DE.query.filter(
                _DE.pet_id.in_(pet_ids)).all()]
            if enr_ids:
                last_dc = (DaycareAttendance.query
                    .filter(DaycareAttendance.enrollment_id.in_(enr_ids))
                    .order_by(DaycareAttendance.check_in_time.desc())
                    .first())
        last_dc_date = last_dc.check_in_time.date() if last_dc else None

        if last_b_date and last_dc_date:
            service_type = 'Boarding' if last_b_date >= last_dc_date else 'Daycare'
        elif last_b_date:
            service_type = 'Boarding'
        elif last_dc_date:
            service_type = 'Daycare'
        else:
            service_type = 'General'

        results.append({
            'id':           u.id,
            'name':         f'{u.first_name} {u.last_name}',
            'phone':        u.phone or '',
            'service_type': service_type,
        })

    return jsonify(results)


# ============================================================
# PLAY GROUP MANAGEMENT
# ============================================================

# Size thresholds (lbs)
SIZE_SMALL  = 25
SIZE_MEDIUM = 50

def get_size_category(weight):
    """Return size category based on weight in lbs."""
    if weight is None: return 'medium'
    weight = float(weight)
    if weight < SIZE_SMALL:  return 'small'
    if weight <= SIZE_MEDIUM: return 'medium'
    return 'large'

def auto_assign_play_group(pet, attendance):
    """
    Automatically assign a play group to a daycare attendance record.
    Uses pet's default group if set, otherwise finds best match by
    size category and temperament. Falls back to any active group
    of matching size.
    """
    from app.models import PlayGroup

    # Use pet's default group if configured
    if pet.default_play_group_id:
        attendance.play_group_id = pet.default_play_group_id
        return

    size     = get_size_category(pet.weight)
    temp     = pet.temperament or 'calm'

    # Try exact size + temperament match first
    group = PlayGroup.query.filter_by(
        size_category=size, temperament=temp, active=True
    ).first()

    # Fall back to mixed temperament group of same size
    if not group:
        group = PlayGroup.query.filter_by(
            size_category=size, temperament='mixed', active=True
        ).first()

    # Fall back to any active group of that size
    if not group:
        group = PlayGroup.query.filter_by(
            size_category=size, active=True
        ).first()

    if group:
        attendance.play_group_id = group.id


@bp.route('/play-groups')
@login_required
@admin_required
def play_groups():
    """Play group management page."""
    from app.models import PlayGroup, DaycareAttendance
    from datetime import date

    today  = date.today()
    groups = PlayGroup.query.order_by(
        PlayGroup.size_category.asc(),
        PlayGroup.temperament.asc()
    ).all()

    # Today's attendance per group
    today_by_group = {}
    for g in groups:
        attendances = (DaycareAttendance.query
            .filter_by(play_group_id=g.id)
            .filter(db.func.date(DaycareAttendance.check_in_time) == today)
            .filter(DaycareAttendance.check_out_time.is_(None))
            .all())
        today_by_group[g.id] = attendances

    return render_template('admin/play_groups.html',
                           groups=groups,
                           today_by_group=today_by_group,
                           today=today)


@bp.route('/play-groups/create', methods=['POST'])
@login_required
@admin_required
def create_play_group():
    from app.models import PlayGroup
    group = PlayGroup(
        name          = request.form.get('name', '').strip(),
        size_category = request.form.get('size_category', 'medium'),
        temperament   = request.form.get('temperament', 'calm'),
        max_capacity  = request.form.get('max_capacity', 10, type=int),
        color         = request.form.get('color', '#0d6efd'),
        active        = True
    )
    db.session.add(group)
    db.session.commit()
    flash(f'Play group "{group.name}" created.', 'success')
    return redirect(url_for('admin.play_groups'))


@bp.route('/play-groups/<int:group_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_play_group(group_id):
    from app.models import PlayGroup
    group = PlayGroup.query.get_or_404(group_id)
    group.name          = request.form.get('name', '').strip() or group.name
    group.size_category = request.form.get('size_category', group.size_category)
    group.temperament   = request.form.get('temperament', group.temperament)
    group.max_capacity  = request.form.get('max_capacity', group.max_capacity, type=int)
    group.color         = request.form.get('color', group.color)
    group.active        = request.form.get('active') == '1'
    db.session.commit()
    flash(f'Play group "{group.name}" updated.', 'success')
    return redirect(url_for('admin.play_groups'))


@bp.route('/play-groups/<int:group_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_play_group(group_id):
    from app.models import PlayGroup
    group = PlayGroup.query.get_or_404(group_id)
    if group.today_count > 0:
        flash('Cannot delete a group with pets currently checked in.', 'danger')
        return redirect(url_for('admin.play_groups'))
    db.session.delete(group)
    db.session.commit()
    flash('Play group deleted.', 'success')
    return redirect(url_for('admin.play_groups'))


@bp.route('/play-groups/reassign/<int:attendance_id>', methods=['POST'])
@login_required
@admin_required
def reassign_play_group(attendance_id):
    """Manually reassign a pet to a different play group."""
    from app.models import DaycareAttendance
    att      = DaycareAttendance.query.get_or_404(attendance_id)
    group_id = request.form.get('play_group_id', type=int)
    att.play_group_id = group_id if group_id else None
    db.session.commit()
    return ('', 204)


# ============================================================
# STAFF NOTICES
# ============================================================

@bp.route('/notices/create', methods=['POST'])
@login_required
@admin_required
def create_notice():
    from app.models import StaffNotice
    from datetime import datetime as dt

    title      = request.form.get('title', '').strip()
    body       = request.form.get('body', '').strip()
    priority   = request.form.get('priority', 'normal')
    expires_in = request.form.get('expires_in', '1', type=int)  # days

    if not title or not body:
        flash('Title and message are required.', 'danger')
        return redirect(url_for('admin.dashboard'))

    expires_at = dt.now().replace(hour=23, minute=59, second=59) + \
                 __import__('datetime').timedelta(days=expires_in - 1)

    notice = StaffNotice(
        title      = title,
        body       = body,
        priority   = priority,
        expires_at = expires_at,
        created_by = current_user.id
    )
    db.session.add(notice)
    db.session.commit()
    flash('Notice posted.', 'success')
    return redirect(url_for('admin.dashboard'))


@bp.route('/notices/<int:notice_id>/dismiss', methods=['POST'])
@login_required
@admin_required
def dismiss_notice(notice_id):
    from app.models import StaffNotice
    notice = StaffNotice.query.get_or_404(notice_id)
    notice.dismiss_for(current_user.id)
    db.session.commit()
    return ('', 204)


@bp.route('/notices/<int:notice_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_notice(notice_id):
    from app.models import StaffNotice
    notice = StaffNotice.query.get_or_404(notice_id)
    db.session.delete(notice)
    db.session.commit()
    flash('Notice deleted.', 'success')
    return redirect(url_for('admin.dashboard'))


# ============================================================
# SUPPORT TICKETS
# ============================================================

@bp.route('/support', methods=['GET', 'POST'])
@login_required
@admin_required
def support():
    """Staff support ticket submission and history."""
    from app.models import SupportTicket

    if request.method == 'POST':
        ticket_type = request.form.get('ticket_type', '').strip()
        subject     = request.form.get('subject', '').strip()
        description = request.form.get('description', '').strip()

        if not all([ticket_type, subject, description]):
            flash('All fields are required.', 'danger')
            return redirect(url_for('admin.support'))

        ticket = SupportTicket(
            ticket_type  = ticket_type,
            subject      = subject,
            description  = description,
            submitted_by = current_user.id,
            status       = 'open'
        )
        db.session.add(ticket)
        db.session.commit()

        support_phone = current_app.config.get('SUPPORT_PHONE', '')
        if not support_phone:
            current_app.logger.warning('SUPPORT_PHONE not configured — support ticket SMS skipped.')
        else:
            try:
                from app.sms_service import _normalize_phone
                from twilio.rest import Client
                type_labels = {
                    'feature_request': 'Feature Request',
                    'account_issue':   'Account Issue',
                    'standard':        'Standard Request'
                }
                label   = type_labels.get(ticket_type, ticket_type)
                to_e164 = _normalize_phone(support_phone)
                if to_e164:
                    body = (
                        f"\U0001f3ab Ruff Life Support Ticket #{ticket.id}\n"
                        f"Type: {label}\n"
                        f"From: {current_user.first_name} {current_user.last_name}\n"
                        f"Subject: {subject}\n"
                        f"{description[:120]}{'...' if len(description) > 120 else ''}"
                    )
                    client = Client(
                        current_app.config.get('TWILIO_ACCOUNT_SID'),
                        current_app.config.get('TWILIO_AUTH_TOKEN')
                    )
                    client.messages.create(
                        body=body,
                        from_=current_app.config.get('TWILIO_PHONE_NUMBER'),
                        to=to_e164
                    )
            except Exception as e:
                current_app.logger.error(f'Support ticket SMS failed: {e}')

        try:
            from app.jira_service import create_support_ticket_issue
            jira_key, jira_url  = create_support_ticket_issue(ticket)
            ticket.jira_key = jira_key
            ticket.jira_url = jira_url
            db.session.commit()
        except Exception as e:
            current_app.logger.error(f'Jira issue creation failed for ticket {ticket.id}: {e}')

        try:
            from app.audit_service import audit
            audit('ticket.created', 'support_ticket', ticket.id, subject,
                  f'Support ticket "{subject}" submitted by {current_user.first_name} {current_user.last_name}')
        except Exception: pass

        if ticket.jira_key:
            flash(f'Support ticket #{ticket.id} submitted — tracked as {ticket.jira_key}.', 'success')
        else:
            flash(f'Support ticket #{ticket.id} submitted successfully!', 'success')
        return redirect(url_for('admin.support'))

    # ── GET ───────────────────────────────────────────────────────────────────
    status_filter = request.args.get('status', '')

    if current_user.role == 'admin':
        all_tickets = SupportTicket.query.order_by(SupportTicket.created_at.desc()).all()
    else:
        all_tickets = SupportTicket.query.filter_by(
            submitted_by=current_user.id
        ).order_by(SupportTicket.created_at.desc()).all()

    counts = {
        'open':        sum(1 for t in all_tickets if t.status == 'open'),
        'in_progress': sum(1 for t in all_tickets if t.status == 'in_progress'),
        'resolved':    sum(1 for t in all_tickets if t.status == 'resolved'),
        'total':       len(all_tickets),
    }

    if status_filter in ('open', 'in_progress', 'resolved'):
        tickets = [t for t in all_tickets if t.status == status_filter]
    else:
        tickets = all_tickets

    # ── MTD time ticker ───────────────────────────────────────────────────────
    from datetime import datetime as _dt
    from app.models import TicketTimeSession
    _now       = _dt.now()
    _mtd_start = _now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    mtd_sessions = TicketTimeSession.query.filter(
        TicketTimeSession.ended_at >= _mtd_start
    ).all()
    mtd_minutes = sum(s.minutes for s in mtd_sessions if s.minutes)

    # Include any currently running session started this month
    active_tickets = SupportTicket.query.filter(
        SupportTicket.active_session_started.isnot(None)
    ).all()
    for t in active_tickets:
        if t.active_session_started and t.active_session_started >= _mtd_start:
            elapsed = int((_now - t.active_session_started).total_seconds() // 60)
            mtd_minutes += max(0, elapsed)

    mtd_hours   = mtd_minutes // 60
    mtd_mins    = mtd_minutes % 60
    mtd_display = f'{mtd_hours}h {mtd_mins}m' if mtd_hours else f'{mtd_mins}m'
    mtd_label   = _now.strftime('%B %Y')
    # ── END MTD ───────────────────────────────────────────────────────────────

    return render_template('admin/support.html',
                           tickets=tickets,
                           counts=counts,
                           status_filter=status_filter,
                           mtd_display=mtd_display,
                           mtd_label=mtd_label,
                           mtd_minutes=mtd_minutes)
@bp.route('/support/export')
@login_required
@admin_required
def export_support_tickets():
    """Export support tickets as CSV, filtered by status if provided."""
    import csv
    import io
    from app.models import SupportTicket

    status = request.args.get('status', '').strip()
    q = SupportTicket.query.order_by(SupportTicket.created_at.desc())
    if status:
        q = q.filter_by(status=status)
    tickets = q.all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Ticket #', 'Type', 'Subject', 'Status', 'Submitted By',
                     'Created', 'Updated', 'Time Invested (min)', 'Description'])
    for t in tickets:
        submitter = f'{t.submitter.first_name} {t.submitter.last_name}' if t.submitter else '—'
        writer.writerow([
            t.id,
            t.type_label,
            t.subject,
            t.status.replace('_', ' ').title(),
            submitter,
            t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else '',
            t.updated_at.strftime('%Y-%m-%d %H:%M') if t.updated_at else '',
            t.total_minutes or 0,
            t.description,
        ])

    filename = f'support_tickets{"_" + status if status else ""}.csv'
    from flask import Response
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'}
    )


@bp.route('/support/<int:ticket_id>/status', methods=['POST'])
@login_required
@admin_required
def update_ticket_status(ticket_id):
    from app.models import SupportTicket
    from datetime import datetime as dt
    ticket     = SupportTicket.query.get_or_404(ticket_id)
    old_status = ticket.status
    new_status = request.form.get('status', ticket.status)
    if old_status == 'working' and new_status != 'working' and ticket.is_active_session:
        _close_active_session(ticket, note='Session closed on status change')
    ticket.status     = new_status
    ticket.updated_at = dt.now()
    db.session.commit()
    if new_status == 'resolved' and old_status != 'resolved':
        try:
            submitter = ticket.submitter
            if submitter and submitter.phone:
                from app.sms_service import _normalize_phone
                from app.models import SmsMessage
                from twilio.rest import Client
                to_e164     = _normalize_phone(submitter.phone)
                from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
                if to_e164:
                    sms_body = (
                        f"Hi {submitter.first_name}, your support ticket "
                        f"#{ticket.id} '{ticket.subject}' has been resolved. "
                        f"Total time spent: {ticket.format_time()}. "
                        f"View it at rufflife.app/admin/support/{ticket.id}"
                    )
                    client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                                     current_app.config.get('TWILIO_AUTH_TOKEN'))
                    message = client.messages.create(body=sms_body, from_=from_number, to=to_e164)
                    log = SmsMessage(user_id=submitter.id, direction='outbound',
                                     from_number=from_number, to_number=to_e164,
                                     body=sms_body, twilio_sid=message.sid, is_read=True)
                    db.session.add(log)
                    db.session.commit()
        except Exception as e:
            current_app.logger.error(f'Ticket resolved SMS failed: {e}')
    flash(f'Ticket #{ticket_id} updated to {ticket.status.replace("_", " ").title()}.', 'success')
    return redirect(url_for('admin.support'))


@bp.route('/support/<int:ticket_id>', methods=['GET'])
@login_required
@admin_required
def support_ticket_detail(ticket_id):
    from app.models import SupportTicket
    ticket = SupportTicket.query.get_or_404(ticket_id)
    if current_user.role != 'admin' and ticket.submitted_by != current_user.id:
        flash('You do not have permission to view that ticket.', 'danger')
        return redirect(url_for('admin.support'))
    return render_template('admin/support_ticket.html', ticket=ticket)


@bp.route('/support/<int:ticket_id>/reply', methods=['POST'])
@login_required
@admin_required
def support_ticket_reply(ticket_id):
    from app.models import SupportTicket, TicketComment
    from datetime import datetime as dt
    ticket = SupportTicket.query.get_or_404(ticket_id)
    body   = request.form.get('body', '').strip()
    if not body:
        flash('Reply cannot be empty.', 'danger')
        return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))
    comment = TicketComment(
        ticket_id  = ticket_id,
        user_id    = current_user.id,
        body       = body,
        created_at = dt.now()
    )
    db.session.add(comment)
    if ticket.status == 'open':
        ticket.status     = 'in_progress'
        ticket.updated_at = dt.now()
    db.session.commit()
    flash('Reply added.', 'success')
    return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))

# ============================================================
# INCIDENT MANAGEMENT
# ============================================================

@bp.route('/incidents')
@login_required
@admin_required
def incidents():
    """Incident log dashboard."""
    from app.models import Incident, Pet
    severity_filter = request.args.get('severity', 'all')
    status_filter   = request.args.get('status', 'all')

    query = Incident.query
    if severity_filter != 'all':
        query = query.filter_by(severity=severity_filter)
    if status_filter != 'all':
        query = query.filter_by(status=status_filter)

    all_incidents = query.order_by(Incident.incident_date.desc()).all()
    all_pets      = Pet.query.filter_by(is_active=True).order_by(Pet.name).all()

    return render_template('admin/incidents.html',
                           incidents=all_incidents,
                           all_pets=all_pets,
                           severity_filter=severity_filter,
                           status_filter=status_filter,
                           now=datetime.now())


@bp.route('/incidents/log', methods=['POST'])
@login_required
@admin_required
def log_incident():
    """Log a new incident."""
    from app.models import Incident, Pet
    from datetime import datetime as dt

    pet_id        = request.form.get('pet_id', type=int)
    incident_type = request.form.get('incident_type', '').strip()
    severity      = request.form.get('severity', 'minor')
    description   = request.form.get('description', '').strip()
    action_taken  = request.form.get('action_taken', '').strip() or None
    notify_owner  = request.form.get('notify_owner') == '1'

    date_str = request.form.get('incident_date', '').strip()
    time_str = request.form.get('incident_time', '').strip()
    if date_str and time_str:
        try:
            incident_date = dt.strptime(f'{date_str} {time_str}', '%Y-%m-%d %H:%M')
        except ValueError:
            incident_date = dt.now()
    else:
        incident_date = dt.now()

    if not all([pet_id, incident_type, description]):
        flash('Pet, incident type, and description are required.', 'danger')
        return redirect(url_for('admin.incidents'))

    pet = Pet.query.get_or_404(pet_id)

    incident = Incident(
        pet_id        = pet_id,
        reported_by   = current_user.id,
        incident_type = incident_type,
        severity      = severity,
        description   = description,
        action_taken  = action_taken,
        owner_notified = False,
        status        = 'open',
        incident_date = incident_date
    )
    db.session.add(incident)
    db.session.commit()

    # Send SMS to owner if requested
    if notify_owner:
        try:
            owner = pet.owner
            if owner and owner.phone:
                from app.sms_service import send_incident_notification_sms
                send_incident_notification_sms(incident)
                incident.owner_notified = True
                db.session.commit()
        except Exception as e:
            current_app.logger.error(f'Incident SMS failed: {e}')

    try:
        from app.audit_service import audit
        audit('incident.created', 'incident', incident.id, pet.name,
              f'{severity.title()} incident ({incident_type}) logged for {pet.name} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Incident logged for {pet.name}.', 'success')
    return redirect(url_for('admin.incident_detail', incident_id=incident.id))


@bp.route('/incidents/<int:incident_id>')
@login_required
@admin_required
def incident_detail(incident_id):
    """View a single incident."""
    from app.models import Incident
    incident = Incident.query.get_or_404(incident_id)
    return render_template('admin/incident_detail.html', incident=incident)


@bp.route('/incidents/<int:incident_id>/resolve', methods=['POST'])
@login_required
@admin_required
def resolve_incident(incident_id):
    """Mark an incident as resolved."""
    from app.models import Incident
    from datetime import datetime as dt
    incident = Incident.query.get_or_404(incident_id)
    incident.status      = 'resolved'
    incident.resolved_at = dt.now()
    resolution = request.form.get('resolution_notes', '').strip()
    if resolution:
        incident.action_taken = (incident.action_taken or '') + f'\n\nResolution: {resolution}'
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('incident.resolved', 'incident', incident_id, f'Incident #{incident_id}',
              f'Incident #{incident_id} resolved by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Incident #{incident.id} marked as resolved.', 'success')
    return redirect(url_for('admin.incidents'))


@bp.route('/incidents/<int:incident_id>/notify', methods=['POST'])
@login_required
@admin_required
def notify_incident_owner(incident_id):
    """Send SMS notification to pet owner about an incident."""
    from app.models import Incident
    incident = Incident.query.get_or_404(incident_id)
    try:
        from app.sms_service import send_incident_notification_sms
        send_incident_notification_sms(incident)
        incident.owner_notified = True
        db.session.commit()
        flash('Owner notified via SMS.', 'success')
    except Exception as e:
        flash(f'SMS failed: {e}', 'danger')
    return redirect(url_for('admin.incident_detail', incident_id=incident_id))


# ── Promo Code Management ─────────────────────────────────────────────────────

@bp.route('/promo-codes')
@login_required
@admin_required
def promo_codes():
    from app.models import PromoCode
    codes = PromoCode.query.order_by(PromoCode.created_at.desc()).all()
    return render_template('admin/promo_codes.html', codes=codes)


@bp.route('/promo-codes/create', methods=['POST'])
@login_required
@admin_required
def create_promo_code():
    from app.models import PromoCode
    code_str = request.form.get('code', '').strip().upper()
    if not code_str:
        flash('Code is required.', 'danger')
        return redirect(url_for('admin.promo_codes'))

    existing = PromoCode.query.filter_by(code=code_str).first()
    if existing:
        flash(f'Code {code_str} already exists.', 'danger')
        return redirect(url_for('admin.promo_codes'))

    expires_raw = request.form.get('expires_at', '').strip()
    expires_at  = None
    if expires_raw:
        try:
            expires_at = datetime.strptime(expires_raw, '%Y-%m-%d')
        except ValueError:
            pass

    code = PromoCode(
        code           = code_str,
        description    = request.form.get('description', '').strip() or None,
        discount_type  = request.form.get('discount_type', 'fixed'),
        discount_value = float(request.form.get('discount_value', 0)),
        active         = True,
        expires_at     = expires_at,
        created_by     = current_user.id,
        created_at     = datetime.now(),
    )
    db.session.add(code)
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('promo.created', 'promo_code', code.id, code_str,
              f'Promo code {code_str} created by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Promo code {code_str} created.', 'success')
    return redirect(url_for('admin.promo_codes'))


@bp.route('/promo-codes/<int:code_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_promo_code(code_id):
    from app.models import PromoCode
    code = PromoCode.query.get_or_404(code_id)
    code.active = not code.active
    db.session.commit()
    flash(f'Code {code.code} {"activated" if code.active else "deactivated"}.', 'info')
    return redirect(url_for('admin.promo_codes'))


@bp.route('/promo-codes/<int:code_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_promo_code(code_id):
    from app.models import PromoCode, PromoCodeUse
    code = PromoCode.query.get_or_404(code_id)
    PromoCodeUse.query.filter_by(promo_code_id=code.id).delete()
    db.session.delete(code)
    db.session.commit()
    flash(f'Code {code.code} deleted.', 'info')
    return redirect(url_for('admin.promo_codes'))


# ── Apply promo code to customer invoice ──────────────────────────────────────

@bp.route('/customers/<int:customer_id>/apply-promo', methods=['POST'])
@login_required
@admin_required
def apply_promo_to_customer(customer_id):
    from app.loyalty_service import validate_promo_code, apply_promo_code
    customer  = User.query.get_or_404(customer_id)
    code_str  = request.form.get('promo_code', '').strip()
    base_amt  = float(request.form.get('base_amount', 0) or 0)

    code, err = validate_promo_code(code_str, customer.id)
    if err:
        flash(err, 'danger')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    apply_promo_code(code, customer, base_amt, db)
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer.promo_applied', 'customer', customer_id, cname,
              f'Promo code "{code.code}" applied to {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Promo code {code.code} applied — {code.display_value()}.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


# ── Apply loyalty credit ──────────────────────────────────────────────────────

@bp.route('/customers/<int:customer_id>/apply-credit/<int:credit_id>', methods=['POST'])
@login_required
@admin_required
def apply_loyalty_credit_route(customer_id, credit_id):
    from app.models import LoyaltyCredit
    from app.loyalty_service import apply_loyalty_credit
    customer = User.query.get_or_404(customer_id)
    credit   = LoyaltyCredit.query.get_or_404(credit_id)
    if credit.customer_id != customer.id:
        flash('Credit does not belong to this customer.', 'danger')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))
    if not credit.is_pending:
        flash('This credit has already been applied.', 'warning')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))
    apply_loyalty_credit(credit, customer, db)
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer.loyalty_credit_applied', 'customer', customer_id, cname,
              f'Loyalty credit of ${float(credit.amount):.2f} applied to {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Loyalty credit of ${float(credit.amount):.2f} applied to invoice adjustments.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


# ── Loyalty overview (all customers with pending credits) ─────────────────────

@bp.route('/loyalty')
@login_required
@admin_required
def loyalty_overview():
    from app.models import LoyaltyCredit
    from app.loyalty_service import get_boarding_progress, get_daycare_progress
    pending = (LoyaltyCredit.query
               .filter_by(status='pending')
               .order_by(LoyaltyCredit.earned_at.desc())
               .all())
    return render_template('admin/loyalty_overview.html', pending=pending)


# ── Ticket Time Tracking ──────────────────────────────────────────────────────

@bp.route('/support/<int:ticket_id>/start-work', methods=['POST'])
@login_required
@admin_required
def ticket_start_work(ticket_id):
    """Start a work session on a ticket — status becomes 'working'."""
    from app.models import SupportTicket, TicketTimeSession
    ticket = SupportTicket.query.get_or_404(ticket_id)
    if ticket.is_active_session:
        flash('A work session is already active on this ticket.', 'warning')
        return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))
    ticket.status                 = 'working'
    ticket.active_session_started = datetime.now()
    ticket.active_session_user_id = current_user.id
    ticket.updated_at             = datetime.now()
    db.session.commit()
    flash('Work session started — timer is running.', 'success')
    return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))


@bp.route('/support/<int:ticket_id>/pause-work', methods=['POST'])
@login_required
@admin_required
def ticket_pause_work(ticket_id):
    """End the active work session and log elapsed time."""
    from app.models import SupportTicket, TicketTimeSession
    ticket = SupportTicket.query.get_or_404(ticket_id)
    if not ticket.is_active_session:
        flash('No active work session to pause.', 'warning')
        return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))
    _close_active_session(ticket, note=request.form.get('note', '').strip() or None)
    ticket.status = 'in_progress'
    db.session.commit()
    flash(f'Work session paused. Total time: {ticket.format_time()}.', 'info')
    return redirect(url_for('admin.support_ticket_detail', ticket_id=ticket_id))


def _close_active_session(ticket, note=None):
    """Close the active timer session, log it, and add minutes to total."""
    from app.models import TicketTimeSession
    if not ticket.active_session_started:
        return
    ended_at = datetime.now()
    delta    = ended_at - ticket.active_session_started
    minutes  = max(1, int(delta.total_seconds() // 60))
    session  = TicketTimeSession(
        ticket_id  = ticket.id,
        user_id    = ticket.active_session_user_id,
        started_at = ticket.active_session_started,
        ended_at   = ended_at,
        minutes    = minutes,
        note       = note,
    )
    db.session.add(session)
    ticket.total_minutes           = (ticket.total_minutes or 0) + minutes
    ticket.active_session_started  = None
    ticket.active_session_user_id  = None

@bp.route('/reports/waiver-acceptance')
@login_required
@admin_required
def waiver_report():
    from app.models import User
    all_customers = User.query.filter_by(role='customer', is_active=True).order_by(User.last_name).all()
    
    # Safely check for waiver_accepted attribute
    accepted = []
    not_accepted = []
    
    for c in all_customers:
        # Use getattr with default False to safely check
        if getattr(c, 'waiver_accepted', False):
            accepted.append(c)
        else:
            not_accepted.append(c)
    
    return render_template('admin/waiver_report.html',
        all_customers=all_customers,
        accepted=accepted,
        not_accepted=not_accepted,
        total=len(all_customers))

@bp.route('/customer/<int:customer_id>/waiver-reminder-sms', methods=['POST'])
@login_required
@admin_required
def send_waiver_reminder_sms(customer_id):
    """Send a waiver reminder SMS to a customer who hasn't signed yet."""
    from app.models import User, SmsMessage
    from app.sms_service import _normalize_phone
    from twilio.rest import Client

    customer = User.query.get_or_404(customer_id)

    if getattr(customer, 'waiver_accepted', False):
        flash(f'{customer.first_name} {customer.last_name} has already accepted the waiver.', 'info')
        return redirect(url_for('admin.waiver_report'))

    if not customer.phone:
        flash(f'{customer.first_name} {customer.last_name} has no phone number on file.', 'danger')
        return redirect(url_for('admin.waiver_report'))

    try:
        to_e164     = _normalize_phone(customer.phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        body = (
            f"Hi {customer.first_name}! This is Ruff Life Retreat. "
            f"Please log in to your customer portal to review and sign your service waiver: "
            f"https://rufflife.app/login . "
            f"Questions? Reply to this message or call us. — Ruff Life Retreat"
        )
        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                         current_app.config.get('TWILIO_AUTH_TOKEN'))
        message = client.messages.create(body=body, from_=from_number, to=to_e164)
        log = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(log)
        db.session.commit()
        try:
            from app.audit_service import audit
            cname = f'{customer.first_name} {customer.last_name}'
            audit('customer.waiver_reminder_sent', 'customer', customer_id, cname,
                  f'Waiver reminder SMS sent to {cname} by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Waiver reminder sent to {customer.first_name} {customer.last_name}.', 'success')
    except Exception as e:
        current_app.logger.error(f'Waiver reminder SMS failed for customer {customer_id}: {e}')
        flash(f'Failed to send reminder: {e}', 'danger')

    return redirect(url_for('admin.waiver_report') + '#pending')


@bp.route('/reports/boarding-occupancy')
@login_required
@admin_required
def boarding_occupancy_report():
    """Daily boarding drop-off and pickup report with kennel assignments."""
    from app.models import Boarding, Pet
    from datetime import date, timedelta

    today = date.today()

    # Date range â€” default to current week (Monâ€“Sun) or use query params
    try:
        start_date = date.fromisoformat(request.args.get('start', ''))
    except (ValueError, TypeError):
        start_date = today - timedelta(days=today.weekday())  # Monday

    try:
        end_date = date.fromisoformat(request.args.get('end', ''))
    except (ValueError, TypeError):
        end_date = start_date + timedelta(days=13)  # 2 weeks

    # Clamp range to max 60 days
    if (end_date - start_date).days > 60:
        end_date = start_date + timedelta(days=59)

    # Pull all boardings that overlap the date range
    boardings = Boarding.query.filter(
        Boarding.status.in_(['active', 'completed']),
        Boarding.check_in_date  <= end_date,
        Boarding.check_out_date >= start_date,
    ).order_by(Boarding.check_in_date, Boarding.check_in_time).all()

    # Build day-by-day structure
    days = []
    d = start_date
    while d <= end_date:
        dropoffs = []
        pickups  = []
        staying  = []

        for b in boardings:
            owner = b.pet.owner if b.pet else None
            entry = {
                'id':           b.id,
                'pet_name':     b.pet.name if b.pet else 'â€”',
                'pet_breed':    b.pet.breed or '' if b.pet else '',
                'owner_name':   f'{owner.first_name} {owner.last_name}' if owner else 'â€”',
                'owner_phone':  owner.phone or 'â€”' if owner else 'â€”',
                'check_in_time':  b.check_in_time  or 'â€”',
                'check_out_time': b.check_out_time or 'â€”',
                'kennel_type':  (b.kennel_type or 'kennel').title(),
                'kennel_number': b.kennel_number or 'â€”',
                'kennel_label': f'{(b.kennel_type or "Kennel").title()} #{b.kennel_number}' if b.kennel_number else 'Unassigned',
                'status':       b.status,
                'nights':       (b.check_out_date - b.check_in_date).days,
            }
            if b.check_in_date == d:
                dropoffs.append(entry)
            elif b.check_out_date == d:
                pickups.append(entry)
            elif b.check_in_date < d < b.check_out_date:
                staying.append(entry)

        # Sort by time
        def sort_time(e):
            t = e['check_in_time'] if e in dropoffs else e['check_out_time']
            return t if t and t != 'â€”' else '99:99'

        dropoffs.sort(key=lambda e: e['check_in_time']  or '99:99')
        pickups.sort( key=lambda e: e['check_out_time'] or '99:99')
        staying.sort( key=lambda e: e['kennel_label'])

        days.append({
            'date':         d,
            'is_today':     d == today,
            'is_past':      d < today,
            'dropoffs':     dropoffs,
            'pickups':      pickups,
            'staying':      staying,
            'total_guests': len(dropoffs) + len(staying),
        })
        d += timedelta(days=1)

    # Navigation â€” prev/next 2-week windows
    prev_start = start_date - timedelta(days=14)
    next_start = start_date + timedelta(days=14)

    from datetime import timedelta as _td
    return render_template('admin/boarding_occupancy.html',
        days=days,
        start_date=start_date,
        end_date=end_date,
        prev_start=prev_start,
        next_start=next_start,
        today=today,
        timedelta=_td,
    )





# ============================================================
# BOARDING CAPACITY VIEW
# ============================================================

def _capacity_override_for_date(d):
    """Return the CapacityOverride row whose range covers date d, or None."""
    from app.models import CapacityOverride
    return CapacityOverride.query.filter(
        CapacityOverride.start_date <= d,
        CapacityOverride.end_date   >= d,
    ).order_by(CapacityOverride.created_at.desc()).first()


@bp.route('/boarding/capacity')
@login_required
@admin_required
def boarding_capacity():
    """Boarding capacity page — pie chart + date picker + overrides."""
    from datetime import date
    from app.models import CapacityOverride
    overrides = CapacityOverride.query.order_by(
        CapacityOverride.start_date.asc()
    ).all()
    return render_template('admin/boarding_capacity.html',
                           today=date.today(),
                           overrides=overrides)


@bp.route('/boarding/capacity-data')
@login_required
@admin_required
def boarding_capacity_data():
    """AJAX: return capacity breakdown JSON for a given date."""
    from datetime import date as _date
    from app.models import Boarding
    from app.settings_service import get_kennel_capacity

    try:
        d = _date.fromisoformat(request.args.get('date', ''))
    except (ValueError, TypeError):
        d = _date.today()

    override = _capacity_override_for_date(d)
    capacity = override.max_capacity if override else get_kennel_capacity()

    boardings = Boarding.query.filter(
        Boarding.status == 'active',
        Boarding.check_in_date  <= d,
        Boarding.check_out_date >= d,
    ).order_by(Boarding.check_in_date).all()

    arriving  = []
    staying   = []
    departing = []

    for b in boardings:
        owner = b.pet.owner if b.pet else None
        entry = {
            'id':            b.id,
            'pet_name':      b.pet.name if b.pet else '—',
            'pet_breed':     (b.pet.breed or '') if b.pet else '',
            'owner_name':    f'{owner.first_name} {owner.last_name}' if owner else '—',
            'booking_number': b.booking_number or '—',
            'check_in_date':  b.check_in_date.isoformat(),
            'check_out_date': b.check_out_date.isoformat(),
            'check_in_time':  b.check_in_time  or '—',
            'check_out_time': b.check_out_time or '—',
            'nights':         (b.check_out_date - b.check_in_date).days,
            'kennel_label':   f'{(b.kennel_type or "Kennel").title()} #{b.kennel_number}'
                              if b.kennel_number else 'Unassigned',
        }
        if b.check_in_date == d:
            arriving.append(entry)
        elif b.check_out_date == d:
            departing.append(entry)
        else:
            staying.append(entry)

    total     = len(arriving) + len(staying) + len(departing)
    available = max(0, capacity - total)

    override_info = None
    if override:
        override_info = {
            'id':           override.id,
            'start_date':   override.start_date.isoformat(),
            'end_date':     override.end_date.isoformat(),
            'max_capacity': override.max_capacity,
            'note':         override.note or '',
        }

    return {
        'date':      d.isoformat(),
        'capacity':  capacity,
        'total':     total,
        'available': available,
        'arriving':  arriving,
        'staying':   staying,
        'departing': departing,
        'override':  override_info,
    }


@bp.route('/boarding/capacity-overrides', methods=['POST'])
@login_required
@admin_required
def create_capacity_override():
    """Create a new capacity override for a date range."""
    from datetime import date as _date
    from app.models import CapacityOverride
    from flask_login import current_user
    data = request.get_json(silent=True) or {}
    try:
        start = _date.fromisoformat(data['start_date'])
        end   = _date.fromisoformat(data['end_date'])
        cap   = int(data['max_capacity'])
    except (KeyError, ValueError, TypeError):
        return {'ok': False, 'error': 'Invalid input.'}, 400
    if end < start:
        return {'ok': False, 'error': 'End date must be on or after start date.'}, 400
    if cap < 1:
        return {'ok': False, 'error': 'Capacity must be at least 1.'}, 400
    ov = CapacityOverride(
        start_date   = start,
        end_date     = end,
        max_capacity = cap,
        note         = (data.get('note') or '').strip()[:255] or None,
        created_by   = current_user.email,
    )
    db.session.add(ov)
    db.session.commit()
    return {
        'ok': True,
        'id':           ov.id,
        'start_date':   ov.start_date.isoformat(),
        'end_date':     ov.end_date.isoformat(),
        'max_capacity': ov.max_capacity,
        'note':         ov.note or '',
    }


@bp.route('/boarding/capacity-overrides/<int:ov_id>', methods=['DELETE'])
@login_required
@admin_required
def delete_capacity_override(ov_id):
    """Delete a capacity override."""
    from app.models import CapacityOverride
    ov = CapacityOverride.query.get_or_404(ov_id)
    db.session.delete(ov)
    db.session.commit()
    return {'ok': True}


# ============================================================
# FACILITY SETTINGS
# ============================================================

@bp.route('/settings/kennel-capacity', methods=['POST'])
@login_required
@admin_required
def save_kennel_capacity():
    """Save kennel capacity setting from boarding dashboard."""
    from app.settings_service import set_setting, get_kennel_capacity
    try:
        capacity = int(request.form.get('kennel_capacity', 40))
        if capacity < 1 or capacity > 500:
            flash('Capacity must be between 1 and 500.', 'danger')
            return redirect(url_for('admin.boarding_dashboard'))
        old = get_kennel_capacity()
        set_setting('kennel_capacity', capacity, user_id=current_user.id)
        try:
            from app.audit_service import audit
            audit('settings.kennel_capacity', 'facility_setting', None, 'Kennel Capacity',
                  f'Kennel capacity changed from {old} to {capacity} by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Kennel capacity updated to {capacity}.', 'success')
    except (ValueError, TypeError):
        flash('Invalid capacity value.', 'danger')
    return redirect(url_for('admin.boarding_dashboard'))

# ============================================================
# AUDIT LOG — owner-only, not linked from any nav
# ============================================================
@bp.route('/audit-log')
@login_required
def audit_log():
    if current_user.email != 'admin@ruffliferetreat.com':
        flash('Access denied.', 'danger')
        return redirect(url_for('admin.dashboard'))
    from app.models import AuditLog
    PAGE_SIZE = 100
    page = request.args.get('page', 1, type=int)
    filters = {
        'from':   request.args.get('from',   ''),
        'to':     request.args.get('to',     ''),
        'user':   request.args.get('user',   ''),
        'entity': request.args.get('entity', ''),
        'q':      request.args.get('q',      ''),
    }
    query = AuditLog.query
    if filters['from']:
        try:
            from datetime import datetime as _dt
            query = query.filter(AuditLog.timestamp >= _dt.strptime(filters['from'], '%Y-%m-%d'))
        except ValueError: pass
    if filters['to']:
        try:
            from datetime import datetime as _dt, timedelta
            query = query.filter(AuditLog.timestamp < _dt.strptime(filters['to'], '%Y-%m-%d') + timedelta(days=1))
        except ValueError: pass
    if filters['user']:
        query = query.filter(AuditLog.user_id == int(filters['user']))
    if filters['entity']:
        query = query.filter(AuditLog.entity_type == filters['entity'])
    if filters['q']:
        like = f"%{filters['q']}%"
        query = query.filter(
            db.or_(AuditLog.description.ilike(like),
                   AuditLog.entity_name.ilike(like),
                   AuditLog.action.ilike(like),
                   AuditLog.user_name.ilike(like))
        )
    total   = query.count()
    pages   = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    entries = query.order_by(AuditLog.timestamp.desc()).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE).all()
    entity_types = [r[0] for r in db.session.query(AuditLog.entity_type).distinct().all() if r[0]]
    users    = User.query.filter(User.role.in_(['staff','admin'])).order_by(User.last_name).all()
    filtered = any(v for v in filters.values())
    return render_template('admin/audit_log.html',
        entries=entries, total=total, pages=pages, page=page,
        filters=filters, entity_types=sorted(entity_types),
        users=users, filtered=filtered)


@bp.route('/audit-log/export')
@login_required
def audit_log_export():
    if current_user.email != 'admin@ruffliferetreat.com':
        flash('Access denied.', 'danger')
        return redirect(url_for('admin.dashboard'))
    from app.models import AuditLog
    import csv, io
    from flask import Response
    entries = AuditLog.query.order_by(AuditLog.timestamp.desc()).limit(10000).all()
    output  = io.StringIO()
    writer  = csv.writer(output)
    writer.writerow(['Timestamp','User','Email','Action','Entity Type','Entity ID',
                     'Entity Name','Description','IP Address','Extra'])
    for e in entries:
        writer.writerow([
            e.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
            e.user_name or '', e.user_email or '',
            e.action, e.entity_type or '', e.entity_id or '',
            e.entity_name or '', e.description or '',
            e.ip_address or '', e.extra_data or '',
        ])
    return Response(output.getvalue(), mimetype='text/csv',
        headers={'Content-Disposition': 'attachment;filename=rufflife_audit_log.csv'})


@bp.route('/reports/boarding')
@login_required
@staff_required
def boarding_report():
    """
    Boarding History Report — all completed stays with checkout date in a
    date range. Shows pet, owner, check-in/out dates, nights, booking number,
    invoice status, and revenue total for the period.
    Defaults to the current Mon–Sun week.
    """
    from app.models import Invoice, Pet as _Pet
    from datetime import date, timedelta

    today = date.today()
    # Default: Monday–Sunday of the current week
    week_mon  = today - timedelta(days=today.weekday())        # Monday
    week_sun  = week_mon + timedelta(days=6)                   # Sunday

    # Parse ?from and ?to (YYYY-MM-DD)
    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, '').strip())
        except ValueError:
            return fallback

    date_from = _parse('from', week_mon)
    date_to   = _parse('to',   week_sun)
    if date_to < date_from:
        date_to = date_from

    # Prev / next week helpers for quick navigation buttons
    prev_from = date_from - timedelta(days=7)
    prev_to   = date_to   - timedelta(days=7)
    next_from = date_from + timedelta(days=7)
    next_to   = date_to   + timedelta(days=7)

    # Query completed boardings whose checkout date falls in the range
    boardings = Boarding.query.filter(
        Boarding.check_out_date >= date_from,
        Boarding.check_out_date <= date_to,
        Boarding.status == 'completed',
    ).order_by(Boarding.check_out_date.asc(), Boarding.check_in_date.asc()).all()

    rows = []
    revenue_total = 0.0
    for b in boardings:
        pet   = _Pet.query.get(b.pet_id)
        owner = User.query.get(b.user_id)
        if not pet or not owner:
            continue

        nights = (b.check_out_date - b.check_in_date).days if b.check_out_date and b.check_in_date else 0

        if b.invoice:
            amount     = b.invoice.total
            inv_status = b.invoice.status
            inv_number = b.invoice.invoice_number
            inv_url    = url_for('admin.view_invoice', inv_id=b.invoice.id)
        else:
            # Legacy boarding — try to find a matching Payment record
            from app.models import Payment as _Pay
            pay = _Pay.query.filter_by(
                customer_id=b.user_id, service_type='Boarding'
            ).order_by(_Pay.payment_date.asc()).first()
            amount     = pay.amount if pay else 0.0
            inv_status = 'legacy'
            inv_number = None
            inv_url    = url_for('admin.customer_invoice', customer_id=b.user_id, type='boarding')

        if inv_status != 'void':
            revenue_total += amount

        rows.append({
            'boarding':    b,
            'pet':         pet,
            'owner':       owner,
            'nights':      nights,
            'amount':      amount,
            'inv_status':  inv_status,
            'inv_number':  inv_number,
            'inv_url':     inv_url,
        })

    return render_template(
        'admin/boarding_report.html',
        rows=rows,
        date_from=date_from,
        date_to=date_to,
        revenue_total=revenue_total,
        prev_from=prev_from, prev_to=prev_to,
        next_from=next_from, next_to=next_to,
        today=today,
    )


# ---------------------------------------------------------------------------
# Custom Report Builder
# ---------------------------------------------------------------------------

# Column definitions for each service — (key, display_label)
_REPORT_COLUMNS = {
    'boarding': [
        ('booking_number', 'Booking #'),
        ('pet_name', 'Pet Name'),
        ('pet_breed', 'Breed'),
        ('owner_name', 'Owner'),
        ('owner_phone', 'Phone'),
        ('owner_email', 'Email'),
        ('check_in_date', 'Check-In Date'),
        ('check_in_time', 'Check-In Time'),
        ('check_out_date', 'Check-Out Date'),
        ('check_out_time', 'Check-Out Time'),
        ('nights', 'Nights'),
        ('kennel_number', 'Kennel #'),
        ('kennel_type', 'Kennel Type'),
        ('status', 'Status'),
        ('invoice_number', 'Invoice #'),
        ('invoice_status', 'Invoice Status'),
        ('invoice_total', 'Amount'),
    ],
    'daycare': [
        ('date', 'Date'),
        ('pet_name', 'Pet Name'),
        ('owner_name', 'Owner'),
        ('owner_phone', 'Phone'),
        ('check_in_time', 'Check-In'),
        ('check_out_time', 'Check-Out'),
        ('waived', 'Waived'),
        ('payment_status', 'Paid'),
        ('addons', 'Add-ons'),
    ],
    'grooming': [
        ('appointment_date', 'Date'),
        ('pet_name', 'Pet Name'),
        ('pet_breed', 'Breed'),
        ('owner_name', 'Owner'),
        ('owner_phone', 'Phone'),
        ('service_name', 'Service'),
        ('base_price', 'Price'),
        ('status', 'Status'),
        ('notes', 'Notes'),
    ],
    'financials': [
        ('payment_date', 'Payment Date'),
        ('customer_name', 'Customer'),
        ('customer_email', 'Email'),
        ('amount', 'Amount'),
        ('service_type', 'Service Type'),
        ('payment_method', 'Method'),
        ('status', 'Status'),
        ('notes', 'Notes'),
    ],
}

_REPORT_STATUS_OPTIONS = {
    'boarding':   ['active', 'completed', 'cancelled'],
    'daycare':    [],
    'grooming':   ['pending', 'confirmed', 'checked_in', 'completed', 'cancelled'],
    'financials': ['paid', 'outstanding'],
}


def _execute_report(config, date_from, date_to):
    """Run a report config dict and return list-of-dicts rows."""
    import json as _json
    from datetime import datetime as _dt
    service = config.get('service', '')
    columns = config.get('columns', [])
    status_filter = config.get('status_filter', [])
    rows = []

    if service == 'boarding':
        from app.models import Boarding as _B, Pet as _P, User as _U
        q = _B.query.filter(
            _B.check_out_date >= date_from,
            _B.check_out_date <= date_to,
        )
        if status_filter:
            q = q.filter(_B.status.in_(status_filter))
        q = q.order_by(_B.check_out_date.asc(), _B.check_in_date.asc())
        for b in q.all():
            pet = _P.query.get(b.pet_id)
            owner = _U.query.get(b.user_id)
            if not pet or not owner:
                continue
            nights = (b.check_out_date - b.check_in_date).days if b.check_out_date and b.check_in_date else 0
            if b.invoice:
                inv_num = b.invoice.invoice_number or ''
                inv_status = b.invoice.status
                inv_total = f"${b.invoice.total:.2f}"
            else:
                inv_num = ''
                inv_status = 'legacy'
                inv_total = ''
            full = {
                'booking_number': b.booking_number or '',
                'pet_name': pet.name,
                'pet_breed': pet.breed or '',
                'owner_name': f"{owner.first_name} {owner.last_name}",
                'owner_phone': owner.phone or '',
                'owner_email': owner.email or '',
                'check_in_date': b.check_in_date.strftime('%m/%d/%Y') if b.check_in_date else '',
                'check_in_time': b.check_in_time or '',
                'check_out_date': b.check_out_date.strftime('%m/%d/%Y') if b.check_out_date else '',
                'check_out_time': b.check_out_time or '',
                'nights': str(nights),
                'kennel_number': b.kennel_number or '',
                'kennel_type': b.kennel_type or '',
                'status': b.status,
                'invoice_number': inv_num,
                'invoice_status': inv_status,
                'invoice_total': inv_total,
            }
            rows.append({c: full.get(c, '') for c in columns})

    elif service == 'daycare':
        from app.models import DaycareAttendance as _DA, Pet as _P, User as _U
        date_from_dt = _dt.combine(date_from, _dt.min.time())
        date_to_dt = _dt.combine(date_to, _dt.max.time())
        atts = _DA.query.filter(
            _DA.check_in_time >= date_from_dt,
            _DA.check_in_time <= date_to_dt,
        ).order_by(_DA.check_in_time.asc()).all()
        for att in atts:
            enr = att.enrollment
            if not enr:
                continue
            pet = _P.query.get(enr.pet_id)
            owner = _U.query.get(pet.user_id) if pet else None
            if not pet or not owner:
                continue
            full = {
                'date': att.check_in_time.strftime('%m/%d/%Y') if att.check_in_time else '',
                'pet_name': pet.name,
                'owner_name': f"{owner.first_name} {owner.last_name}",
                'owner_phone': owner.phone or '',
                'check_in_time': att.check_in_time.strftime('%I:%M %p') if att.check_in_time else '',
                'check_out_time': att.check_out_time.strftime('%I:%M %p') if att.check_out_time else '',
                'waived': 'Yes' if att.waived else 'No',
                'payment_status': 'Paid' if att.payment_id else 'Unpaid',
                'addons': att.addons or '',
            }
            rows.append({c: full.get(c, '') for c in columns})

    elif service == 'grooming':
        from app.models import Appointment as _AP, Pet as _P, User as _U
        q = _AP.query.filter(
            _AP.appointment_date >= date_from,
            _AP.appointment_date <= date_to,
        )
        if status_filter:
            q = q.filter(_AP.status.in_(status_filter))
        q = q.order_by(_AP.appointment_date.asc())
        for appt in q.all():
            pet = _P.query.get(appt.pet_id)
            owner = _U.query.get(appt.user_id)
            if not pet or not owner:
                continue
            st = appt.service_type
            full = {
                'appointment_date': appt.appointment_date.strftime('%m/%d/%Y') if appt.appointment_date else '',
                'pet_name': pet.name,
                'pet_breed': pet.breed or '',
                'owner_name': f"{owner.first_name} {owner.last_name}",
                'owner_phone': owner.phone or '',
                'service_name': st.name if st else '',
                'base_price': f"${st.base_price:.2f}" if st and st.base_price else '',
                'status': appt.status,
                'notes': appt.notes or '',
            }
            rows.append({c: full.get(c, '') for c in columns})

    elif service == 'financials':
        from app.models import Payment as _Pay, User as _U
        from collections import OrderedDict as _OD
        q = _Pay.query.filter(
            _Pay.payment_date >= date_from,
            _Pay.payment_date <= date_to,
        )
        if status_filter:
            q = q.filter(_Pay.status.in_(status_filter))
        q = q.order_by(_Pay.payment_date.asc(), _Pay.id.asc())

        # Consolidate multiple payments for the same customer / date / service
        # (e.g. one payment per pet when a family boards multiple pets together)
        # into a single row so the report shows one financial event per transaction.
        _seen = _OD()   # key → consolidated dict
        for pay in q.all():
            owner = _U.query.get(pay.customer_id)
            key = (pay.customer_id, str(pay.payment_date), (pay.service_type or '').lower())
            if key in _seen:
                # Accumulate amount; append any distinct notes
                existing = _seen[key]
                existing['_amount'] += pay.amount or 0.0
                if pay.notes and pay.notes not in existing['_raw_notes']:
                    existing['_raw_notes'].append(pay.notes)
            else:
                _seen[key] = {
                    'payment_date': pay.payment_date.strftime('%m/%d/%Y') if pay.payment_date else '',
                    'customer_name': f"{owner.first_name} {owner.last_name}" if owner else '',
                    'customer_email': owner.email if owner else '',
                    '_amount': pay.amount or 0.0,
                    'service_type': pay.service_type or '',
                    'payment_method': pay.payment_method or '',
                    'status': pay.status,
                    '_raw_notes': [pay.notes] if pay.notes else [],
                }
        for consolidated in _seen.values():
            consolidated['amount'] = f"${consolidated['_amount']:.2f}"
            consolidated['notes'] = '; '.join(consolidated['_raw_notes'])
            rows.append({c: consolidated.get(c, '') for c in columns})

    return rows


@bp.route('/reports/builder', methods=['GET', 'POST'])
@login_required
@admin_required
def report_builder():
    """Custom report builder — admin only."""
    import json as _json
    from datetime import date, timedelta

    today = date.today()
    week_mon = today - timedelta(days=today.weekday())
    week_sun = week_mon + timedelta(days=6)

    # Defaults
    service = request.args.get('service', 'boarding')
    date_from_str = request.args.get('from', week_mon.isoformat())
    date_to_str = request.args.get('to', week_sun.isoformat())
    selected_cols = request.args.getlist('cols') or [c[0] for c in _REPORT_COLUMNS.get(service, [])]
    status_filter = request.args.getlist('status_filter')

    try:
        date_from = date.fromisoformat(date_from_str)
    except ValueError:
        date_from = week_mon
    try:
        date_to = date.fromisoformat(date_to_str)
    except ValueError:
        date_to = week_sun

    rows = []
    ran = False
    if request.args.get('run'):
        ran = True
        config = {
            'service': service,
            'columns': selected_cols,
            'status_filter': status_filter,
        }
        rows = _execute_report(config, date_from, date_to)

    return render_template(
        'admin/report_builder.html',
        report_columns=_REPORT_COLUMNS,
        status_options=_REPORT_STATUS_OPTIONS,
        service=service,
        date_from=date_from,
        date_to=date_to,
        selected_cols=selected_cols,
        status_filter=status_filter,
        rows=rows,
        ran=ran,
        today=today,
    )


@bp.route('/reports/builder/save', methods=['POST'])
@login_required
@admin_required
def save_report():
    """Save a report configuration."""
    import json as _json
    from app.models import SavedReport
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    service = request.form.get('service', '')
    date_from_str = request.form.get('date_from', '')
    date_to_str = request.form.get('date_to', '')
    selected_cols = request.form.getlist('cols')
    status_filter = request.form.getlist('status_filter')

    if not name:
        flash('Report name is required.', 'danger')
        return redirect(url_for('admin.report_builder'))

    config = _json.dumps({
        'service': service,
        'columns': selected_cols,
        'status_filter': status_filter,
        'default_date_from': date_from_str,
        'default_date_to': date_to_str,
    })

    rpt = SavedReport(
        name=name,
        description=description,
        config=config,
        created_by=current_user.id,
    )
    db.session.add(rpt)
    db.session.commit()
    flash(f'Report "{name}" saved.', 'success')
    return redirect(url_for('admin.saved_reports'))


@bp.route('/reports/saved')
@login_required
@staff_required
def saved_reports():
    """List all saved reports."""
    from app.models import SavedReport
    reports = SavedReport.query.order_by(SavedReport.created_at.desc()).all()
    return render_template('admin/saved_reports.html', reports=reports)


@bp.route('/reports/saved/<int:report_id>/run')
@login_required
@staff_required
def run_saved_report(report_id):
    """Run a saved report with an optional date override."""
    import json as _json
    from app.models import SavedReport
    from datetime import date
    rpt = SavedReport.query.get_or_404(report_id)
    config = rpt.get_config()

    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, '').strip())
        except ValueError:
            return fallback

    today = date.today()
    try:
        default_from = date.fromisoformat(config.get('default_date_from', ''))
    except ValueError:
        default_from = today
    try:
        default_to = date.fromisoformat(config.get('default_date_to', ''))
    except ValueError:
        default_to = today

    date_from = _parse('from', default_from)
    date_to = _parse('to', default_to)

    rows = _execute_report(config, date_from, date_to)
    col_labels = {k: v for k, v in _REPORT_COLUMNS.get(config.get('service', ''), [])}

    return render_template(
        'admin/run_saved_report.html',
        rpt=rpt,
        config=config,
        rows=rows,
        date_from=date_from,
        date_to=date_to,
        col_labels=col_labels,
        today=today,
        report_columns=_REPORT_COLUMNS,
    )


@bp.route('/reports/saved/<int:report_id>/export')
@login_required
@staff_required
def export_saved_report(report_id):
    """Export a saved report as CSV."""
    import csv, io
    from app.models import SavedReport
    from datetime import date
    rpt = SavedReport.query.get_or_404(report_id)
    config = rpt.get_config()

    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, '').strip())
        except ValueError:
            return fallback

    today = date.today()
    try:
        default_from = date.fromisoformat(config.get('default_date_from', ''))
    except ValueError:
        default_from = today
    try:
        default_to = date.fromisoformat(config.get('default_date_to', ''))
    except ValueError:
        default_to = today

    date_from = _parse('from', default_from)
    date_to = _parse('to', default_to)

    rows = _execute_report(config, date_from, date_to)
    columns = config.get('columns', [])
    col_labels = {k: v for k, v in _REPORT_COLUMNS.get(config.get('service', ''), [])}

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([col_labels.get(c, c) for c in columns])
    for row in rows:
        writer.writerow([row.get(c, '') for c in columns])

    filename = f"{rpt.name.replace(' ', '_')}_{date_from}_{date_to}.csv"
    from flask import Response
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@bp.route('/reports/saved/<int:report_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_saved_report(report_id):
    """Delete a saved report."""
    from app.models import SavedReport
    rpt = SavedReport.query.get_or_404(report_id)
    name = rpt.name
    db.session.delete(rpt)
    db.session.commit()
    flash(f'Report "{name}" deleted.', 'success')
    return redirect(url_for('admin.saved_reports'))


@bp.route('/reports/grooming')
@login_required
@admin_required
def grooming_report():
    """
    Daily Grooming Report — shows boarding guests checking out the day AFTER
    the selected prep date. Selecting 6/17 shows 6/18 pickups so staff know
    what grooming to complete today. Defaults to today → shows tomorrow's pickups.
    """
    from app.models import Boarding, Pet, User, Appointment, ServiceType
    from datetime import date, timedelta, datetime
    import re

    today = date.today()

    # ?date = the PREP date (day staff are doing grooming).
    # report_date = prep_date + 1  (the actual pickup / checkout day).
    date_str = request.args.get('date', '').strip()
    try:
        prep_date = date.fromisoformat(date_str) if date_str else today
    except ValueError:
        prep_date = today
    report_date = prep_date + timedelta(days=1)
    
    # Get all boardings checking out on the selected date.
    # Include 'reserved' so pets not yet checked in still appear on the grooming list.
    checkouts = (Boarding.query
        .filter(Boarding.status.in_(['reserved', 'active', 'completed']))
        .filter(Boarding.check_out_date == report_date)
        .order_by(Boarding.check_out_time.asc())
        .all())

    # For each boarding, find add-ons from associated appointment notes
    grooming_items = []
    _bsvc = ServiceType.query.filter(ServiceType.name.ilike('%boarding%')).first()

    for b in checkouts:
        pet      = Pet.query.get(b.pet_id)
        customer = User.query.get(b.user_id)
        if not pet or not customer:
            continue

        addons = []

        # Priority 1: special_notes (staff-set via boarding detail checkboxes).
        # Use shared parser so behaviour matches the rest of the app.
        # If special_notes contains an explicit "Add-ons:" marker (even empty),
        # staff intentionally set (or cleared) add-ons — do NOT fall back to
        # appointment notes (same guard used by the boarding_detail view).
        _addons_explicitly_set = b.special_notes and 'Add-ons:' in (b.special_notes or '')
        if b.special_notes:
            addons, _ = _parse_addons_from_notes(b.special_notes, structured_only=True)

        # Priority 2: appointment notes for THIS specific stay only
        # (customer-requested add-ons at booking time, matched by check_in_date).
        # Never pull from a different stay's appointment.
        if not addons and not _addons_explicitly_set and _bsvc:
            appt = (Appointment.query
                .filter_by(pet_id=b.pet_id, service_type_id=_bsvc.id)
                .filter(Appointment.appointment_date == b.check_in_date)
                .order_by(Appointment.id.desc())
                .first())
            if appt and appt.notes:
                addons, _ = _parse_addons_from_notes(appt.notes)

        grooming_addons = [a for a in addons if any(
            kw in a.lower() for kw in ['bath', 'nail', 'spa', 'groom']
        )]
        
        if grooming_addons:
            pickup_time = None
            pickup_hour = None
            if b.check_out_time:
                try:
                    # If it's a time/datetime object, format it
                    pickup_time = b.check_out_time.strftime('%I:%M %p')
                    pickup_hour = b.check_out_time.hour
                except AttributeError:
                    # If it's already a string, try to parse and reformat it
                    time_str = str(b.check_out_time).strip()
                    try:
                        # Try parsing as HH:MM:SS or HH:MM (24-hour format)
                        if ':' in time_str:
                            parts = time_str.split(':')
                            hour = int(parts[0])
                            minute = int(parts[1])
                            pickup_hour = hour

                            # Convert to 12-hour format
                            period = 'AM' if hour < 12 else 'PM'
                            display_hour = hour if hour <= 12 else hour - 12
                            if display_hour == 0:
                                display_hour = 12

                            pickup_time = f"{display_hour:02d}:{minute:02d} {period}"
                        else:
                            # If no colon, use as-is
                            pickup_time = time_str
                    except (ValueError, IndexError):
                        # If parsing fails, use the string as-is
                        pickup_time = time_str
                except Exception:
                    # Fallback to string representation
                    pickup_time = str(b.check_out_time)

            grooming_items.append({
                'boarding':     b,
                'pet':          pet,
                'customer':     customer,
                'addons':       grooming_addons,
                'pickup_time':  pickup_time,
                'pickup_hour':  pickup_hour,
                'kennel':       (f'{(b.kennel_type or "Kennel").title()} #{b.kennel_number}'
                                 if b.kennel_number else 'Unassigned'),
                'notes':        b.special_notes or '',
            })
    
    grooming_items.sort(key=lambda x: (
        x['pickup_time'] is None,
        x['pickup_time'] or ''
    ))

    return render_template('admin/grooming_report.html',
                           grooming_items=grooming_items,
                           report_date=report_date,
                           prep_date=prep_date,
                           today=today,
                           generated_at=datetime.now().strftime('%B %d, %Y at %I:%M %p'))


# ── RESTORED: delete_customer_photo (lost in full deploy) ────────────────────
@bp.route('/customers/<int:customer_id>/photos/<int:photo_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_customer_photo(customer_id, photo_id):
    """Delete a photo from a customer's gallery (file + DB record)."""
    from app.models import CustomerPhoto

    photo = CustomerPhoto.query.get_or_404(photo_id)

    # Ensure the photo actually belongs to this customer
    if photo.user_id != customer_id:
        flash('Photo does not belong to this customer.', 'danger')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    # Resolve the stored filename regardless of column naming
    file_ref = (getattr(photo, 'file_path', None)
                or getattr(photo, 'photo_path', None)
                or getattr(photo, 'filename', None))

    if file_ref:
        try:
            full_path = os.path.join('app/static/uploads', file_ref)
            if os.path.exists(full_path):
                os.remove(full_path)
        except Exception:
            pass  # DB record removal still proceeds even if file is gone

    db.session.delete(photo)
    db.session.commit()

    # Audit log
    try:
        from app.audit_service import audit
        audit('customer_photo.deleted', 'customer_photo', photo_id,
              f'Photo #{photo_id}',
              f'Photo #{photo_id} deleted from customer #{customer_id} by '
              f'{current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    flash('Photo deleted.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


# ── RESTORED: send_balance_reminder (lost in full deploy) ────────────────────
@bp.route('/customers/<int:customer_id>/send-balance-reminder', methods=['POST'])
@login_required
@admin_required
def send_balance_reminder(customer_id):
    """Send an outstanding balance reminder SMS to a customer."""
    from app.models import Payment, SmsMessage
    from app.sms_service import _normalize_phone
    from twilio.rest import Client
    from flask import current_app

    customer = User.query.get_or_404(customer_id)

    outstanding = Payment.query.filter_by(
        customer_id=customer_id, status='outstanding'
    ).all()
    total = sum(p.amount for p in outstanding)

    if not customer.phone:
        flash('No phone number on file — SMS not sent.', 'danger')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    if total <= 0:
        flash('No outstanding balance to remind about.', 'warning')
        return redirect(url_for('admin.customer_detail', customer_id=customer_id))

    try:
        to_e164     = _normalize_phone(customer.phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        body = (
            f"Hi {customer.first_name}, this is a friendly reminder that you have "
            f"an outstanding balance of ${total:.2f} with Ruff Life Retreat. "
            f"Please contact us at {current_app.config.get('BUSINESS_PHONE', '(912) 648-2295')} "
            f"at your earliest convenience. Thank you!"
        )
        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                         current_app.config.get('TWILIO_AUTH_TOKEN'))
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True
        )
        db.session.add(log)
        db.session.commit()
        try:
            from app.audit_service import audit
            cname = f'{customer.first_name} {customer.last_name}'
            audit('customer.balance_reminder_sent', 'customer', customer_id, cname,
                  f'Balance reminder SMS sent to {cname} (${total:.2f} outstanding) by {current_user.first_name} {current_user.last_name}')
        except Exception: pass
        flash(f'Balance reminder sent to {customer.first_name} for ${total:.2f}.', 'success')
    except Exception as e:
        current_app.logger.error(f'Balance reminder SMS failed: {e}')
        flash(f'Failed to send reminder: {e}', 'danger')

    return redirect(request.referrer or url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/customer/<int:customer_id>/waiver-reset', methods=['POST'])
@login_required
@admin_required
def customer_waiver_reset(customer_id):
    """Clear a customer's waiver acceptance so they must re-sign."""
    customer = User.query.get_or_404(customer_id)
    customer.waiver_accepted    = False
    customer.waiver_accepted_at = None
    db.session.commit()
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer.waiver_reset', 'customer', customer_id, cname,
              f'Waiver acceptance reset for {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Waiver acceptance cleared for {customer.first_name} {customer.last_name}. '
          'They will need to re-sign the next time they log in.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


@bp.route('/customer/<int:customer_id>/waiver-accept', methods=['POST'])
@login_required
@admin_required
def customer_waiver_accept(customer_id):
    """Mark a customer's waiver as accepted on behalf of staff (e.g. paper waiver collected)."""
    from datetime import datetime as _dt
    customer = User.query.get_or_404(customer_id)
    customer.waiver_accepted    = True
    customer.waiver_accepted_at = _dt.now()
    db.session.commit()
    try:
        from app.audit_service import audit
        cname = f'{customer.first_name} {customer.last_name}'
        audit('customer.waiver_accepted', 'customer', customer_id, cname,
              f'Waiver manually marked accepted for {cname} by {current_user.first_name} {current_user.last_name}')
    except Exception: pass
    flash(f'Waiver marked as accepted for {customer.first_name} {customer.last_name}.', 'success')
    return redirect(url_for('admin.customer_detail', customer_id=customer_id))


# ─────────────────────────────────────────────────────────────────────────────
# Staff Management
# ─────────────────────────────────────────────────────────────────────────────

@bp.route('/settings/staff')
@login_required
@admin_required
def staff_management():
    """List all staff and admin accounts."""
    staff = User.query.filter(
        db.or_(User.is_admin == True, User.role == 'staff')
    ).order_by(User.first_name).all()
    return render_template('admin/staff_management.html', staff=staff)


@bp.route('/settings/staff/create', methods=['POST'])
@login_required
@admin_required
def staff_create():
    """Create a new staff or admin account."""
    first_name = request.form.get('first_name', '').strip()
    last_name  = request.form.get('last_name', '').strip()
    email      = request.form.get('email', '').strip().lower()
    password   = request.form.get('password', '').strip()
    role       = request.form.get('role', 'staff')  # 'staff' or 'admin'

    if not all([first_name, last_name, email, password]):
        flash('All fields are required.', 'danger')
        return redirect(url_for('admin.staff_management'))

    if User.query.filter_by(email=email).first():
        flash(f'An account with email {email} already exists.', 'danger')
        return redirect(url_for('admin.staff_management'))

    is_admin_flag = (role == 'admin')
    new_user = User(
        first_name          = first_name,
        last_name           = last_name,
        email               = email,
        role                = role,
        is_admin            = is_admin_flag,
        is_active           = True,
        onboarding_complete = True,
        waiver_accepted     = True,
    )
    new_user.set_password(password)
    db.session.add(new_user)
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('staff.created', 'user', new_user.id,
              f'{first_name} {last_name}',
              f'Staff account created by {current_user.first_name} {current_user.last_name} — role: {role}')
    except Exception:
        pass

    flash(f'Account created for {first_name} {last_name} ({role}).', 'success')
    return redirect(url_for('admin.staff_management'))


@bp.route('/settings/staff/<int:user_id>/toggle', methods=['POST'])
@login_required
@admin_required
def staff_toggle(user_id):
    """Activate or deactivate a staff account."""
    if user_id == current_user.id:
        return jsonify({'ok': False, 'error': 'Cannot deactivate your own account.'}), 400
    user = User.query.get_or_404(user_id)
    user.is_active = not user.is_active
    db.session.commit()
    state = 'activated' if user.is_active else 'deactivated'
    try:
        from app.audit_service import audit
        audit(f'staff.{state}', 'user', user.id,
              f'{user.first_name} {user.last_name}',
              f'Account {state} by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass
    return jsonify({'ok': True, 'active': user.is_active, 'state': state})


@bp.route('/settings/staff/<int:user_id>/reset-password', methods=['POST'])
@login_required
@admin_required
def staff_reset_password(user_id):
    """Set a new password for a staff account."""
    user     = User.query.get_or_404(user_id)
    password = request.form.get('password', '').strip()
    if len(password) < 6:
        flash('Password must be at least 6 characters.', 'danger')
        return redirect(url_for('admin.staff_management'))
    user.set_password(password)
    db.session.commit()
    flash(f'Password updated for {user.first_name} {user.last_name}.', 'success')
    return redirect(url_for('admin.staff_management'))


@bp.route('/settings/staff/<int:user_id>/role', methods=['POST'])
@login_required
@admin_required
def staff_change_role(user_id):
    """Change a staff member's role between admin and read-only staff."""
    if user_id == current_user.id:
        return jsonify({'ok': False, 'error': 'Cannot change your own role.'}), 400
    user     = User.query.get_or_404(user_id)
    new_role = request.json.get('role', 'staff')
    if new_role not in ('staff', 'admin'):
        return jsonify({'ok': False, 'error': 'Invalid role.'}), 400
    user.role     = new_role
    user.is_admin = (new_role == 'admin')
    db.session.commit()
    try:
        from app.audit_service import audit
        audit('staff.role_changed', 'user', user.id,
              f'{user.first_name} {user.last_name}',
              f'Role changed to {new_role} by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass
    return jsonify({'ok': True, 'role': new_role})


# ─────────────────────────────────────────────────────────────────────────────
# Business Settings
# ─────────────────────────────────────────────────────────────────────────────

_BUSINESS_SETTING_DEFAULTS = {
    # business info
    'business_name':             'Ruff Life Retreat',
    'business_address':          '',
    'business_phone':            '',
    'business_domain':           'rufflife.app',
    'business_zelle':            '',
    # rates
    'boarding_rate_primary':     '40',
    'boarding_rate_additional':  '25',
    'daycare_rate_single':       '25',
    'daycare_rate_multi':        '20',
    'daycare_rate_regular':      '30',
    'addon_spa_bath_nails':      '20',
    'addon_spa_bath':            '15',
    'addon_nail_trim':           '10',
    'kennel_capacity':           '40',
    # SMS notification toggles
    'sms_boarding_approval':     '1',
    'sms_boarding_cancellation': '1',
    'sms_estimate':              '1',
    'sms_invoice':               '1',
    'sms_payment_receipt':       '1',
    'sms_satisfaction_survey':   '1',
    # booking & availability
    'service_boarding_enabled':  '1',
    'service_daycare_enabled':   '1',
    'booking_min_advance_days':  '1',
    'booking_max_advance_days':  '365',
    'ops_weekday_open':          '07:00',
    'ops_weekday_close':         '18:00',
    'ops_saturday_open':         '07:00',
    'ops_saturday_close':        '11:00',
    'ops_sunday_open':           '15:00',
    'ops_sunday_close':          '18:00',
    # customer portal
    'portal_booking_enabled':        '1',
    'portal_show_faq':               '1',
    'portal_show_gallery':           '1',
    'portal_booking_closed_msg':     'Online booking is temporarily unavailable. Please call us to reserve.',
    'portal_addon_spa_bath_nails':   '1',
    'portal_addon_spa_bath':         '1',
    'portal_addon_nail_trim':        '1',
    # SMS templates
    'sms_tpl_booking_approved': (
        "✅ Great news, {first_name}! Your boarding request for {pet_name} has been approved. "
        "Ref: {booking_number}. Check-in: {check_in_date} at {check_in_time}. "
        "Check-out: {check_out_date} at {check_out_time}. "
        "Questions? Reply to this message. — {business_name}"
    ),
    'sms_tpl_booking_cancelled': (
        "Hi {first_name}, your boarding reservation for {pet_name} "
        "({check_in_date} to {check_out_date}) has been cancelled. "
        "Please contact us if you have questions. — {business_name}"
    ),
    'sms_tpl_estimate': (
        "Hi {first_name}! Here’s your estimated balance with {business_name}: "
        "${total} ({pet_summary}). View the full breakdown: {link} "
        "Final amount confirmed at checkout."
    ),
    'sms_tpl_invoice': (
        "Hi {first_name}! Your {invoice_type} invoice from {business_name} "
        "is ready — ${total} due. View it here: {link}"
    ),
    'sms_tpl_payment_receipt': (
        "Hi {first_name}! Your {invoice_type} payment of ${total} has been received. "
        "Thank you for choosing {business_name}! "
        "Questions? Call {business_phone} or visit {business_domain}."
    ),
    # policy & fees
    'deposit_required':          '0',
    'deposit_type':              'flat',
    'deposit_amount':            '0',
    'cancellation_hours':        '24',
    'late_fee_enabled':          '0',
    'late_fee_amount':           '0',
    # operations
    'report_card_default_notes': '',
    'checkout_estimate_hour':    '8',
}

_TOGGLE_KEYS = {
    'sms_boarding_approval', 'sms_boarding_cancellation', 'sms_estimate',
    'sms_invoice', 'sms_payment_receipt', 'sms_satisfaction_survey',
    'service_boarding_enabled', 'service_daycare_enabled',
    'portal_booking_enabled', 'portal_show_faq', 'portal_show_gallery',
    'portal_addon_spa_bath_nails', 'portal_addon_spa_bath', 'portal_addon_nail_trim',
    'deposit_required', 'late_fee_enabled',
}

_CONFIG_KEY_MAP = {
    'business_name':            'BUSINESS_NAME',
    'business_domain':          'BUSINESS_DOMAIN',
    'business_phone':           'BUSINESS_PHONE',
    'boarding_rate_primary':    'BOARDING_RATE_PRIMARY',
    'boarding_rate_additional': 'BOARDING_RATE_ADDITIONAL',
    'daycare_rate_single':      'DAYCARE_RATE_SINGLE',
    'daycare_rate_multi':       'DAYCARE_RATE_MULTI',
    'addon_spa_bath_nails':     'ADDON_SPA_BATH_NAILS',
    'addon_spa_bath':           'ADDON_SPA_BATH',
    'addon_nail_trim':          'ADDON_NAIL_TRIM',
}


def _biz_setting(key):
    """Read a business setting from DB with hardcoded fallback."""
    from app.settings_service import get_setting
    db_val = get_setting(key)
    if db_val is not None:
        return db_val
    cfg_key = _CONFIG_KEY_MAP.get(key)
    if cfg_key:
        return current_app.config.get(cfg_key, _BUSINESS_SETTING_DEFAULTS.get(key, ''))
    return _BUSINESS_SETTING_DEFAULTS.get(key, '')


@bp.route('/settings/business', methods=['GET', 'POST'])
@login_required
@admin_required
def business_settings():
    """View and update facility-wide business info, rates, SMS, portal, and policy settings."""
    from app.settings_service import get_setting, set_setting
    from app.models import BlackoutDate, AddonBlackout

    _BOARDING_DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

    if request.method == 'POST':
        import json as _json
        for key in _BUSINESS_SETTING_DEFAULTS:
            if key in _TOGGLE_KEYS:
                val = '1' if request.form.get(key) else '0'
            else:
                val = request.form.get(key, '').strip()
                if val == '' and key not in ('report_card_default_notes', 'portal_booking_closed_msg',
                                              'sms_tpl_booking_approved', 'sms_tpl_booking_cancelled',
                                              'sms_tpl_estimate', 'sms_tpl_invoice', 'sms_tpl_payment_receipt'):
                    continue  # don't overwrite numeric/text fields with blank
            set_setting(key, val, user_id=current_user.id)

        # Boarding hours — serialize per-day form fields to JSON
        _SLOT_DEFAULTS = {
            'dropoff': ('07:00', '18:00'),
            'pickup':  ('07:00', '18:00'),
            'lunch':   ('12:00', '13:30'),
        }
        for slot in ('dropoff', 'pickup', 'lunch'):
            o_def, c_def = _SLOT_DEFAULTS[slot]
            hours = {}
            for day in _BOARDING_DAYS:
                hours[day] = {
                    'open':   request.form.get(f'boarding_{slot}_{day}_open', o_def) or o_def,
                    'close':  request.form.get(f'boarding_{slot}_{day}_close', c_def) or c_def,
                    'closed': bool(request.form.get(f'boarding_{slot}_{day}_closed')),
                }
            set_setting(f'boarding_{slot}_hours', _json.dumps(hours), user_id=current_user.id)

        try:
            from app.audit_service import audit
            audit('settings.business.updated', 'settings', None, 'Business Settings',
                  f'Business settings updated by {current_user.first_name} {current_user.last_name}')
        except Exception:
            pass

        flash('Settings saved.', 'success')
        return redirect(url_for('admin.business_settings') + '#' + request.form.get('_tab', 'info'))

    import json as _json
    _DEFAULT_DAY_DROPOFF = {'open': '07:00', 'close': '18:00', 'closed': False}
    _DEFAULT_DAY_PICKUP  = {'open': '07:00', 'close': '18:00', 'closed': False}
    _DROPOFF_DEFAULTS = {
        'monday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'tuesday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'wednesday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'thursday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'friday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'saturday': {'open': '07:00', 'close': '11:00', 'closed': False},
        'sunday': {'open': '15:00', 'close': '18:00', 'closed': True},
    }
    _PICKUP_DEFAULTS = {
        'monday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'tuesday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'wednesday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'thursday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'friday': {'open': '07:00', 'close': '18:00', 'closed': False},
        'saturday': {'open': '17:00', 'close': '18:00', 'closed': False},
        'sunday': {'open': '15:00', 'close': '18:00', 'closed': False},
    }
    try:
        raw = get_setting('boarding_dropoff_hours')
        dropoff_hours = _json.loads(raw) if raw and raw != '{}' else {}
    except Exception:
        dropoff_hours = {}
    try:
        raw = get_setting('boarding_pickup_hours')
        pickup_hours = _json.loads(raw) if raw and raw != '{}' else {}
    except Exception:
        pickup_hours = {}
    try:
        raw = get_setting('boarding_lunch_hours')
        lunch_hours = _json.loads(raw) if raw and raw != '{}' else {}
    except Exception:
        lunch_hours = {}
    _LUNCH_DEFAULT = {'open': '12:00', 'close': '13:30', 'closed': False}
    for day in _BOARDING_DAYS:
        dropoff_hours.setdefault(day, dict(_DROPOFF_DEFAULTS[day]))
        pickup_hours.setdefault(day, dict(_PICKUP_DEFAULTS[day]))
        lunch_hours.setdefault(day, dict(_LUNCH_DEFAULT))

    settings = {key: _biz_setting(key) for key in _BUSINESS_SETTING_DEFAULTS}
    blackouts = BlackoutDate.query.order_by(BlackoutDate.start_date).all()
    addon_blackouts = AddonBlackout.query.order_by(AddonBlackout.start_date).all()

    # Count duplicate vaccination records for the badge
    from app.models import VaccinationRecord
    from collections import defaultdict as _dd
    _vr_all = VaccinationRecord.query.order_by(
        VaccinationRecord.pet_id, VaccinationRecord.vaccine_name).all()
    _vr_groups = _dd(list)
    for _r in _vr_all:
        _vr_groups[(_r.pet_id, _r.vaccine_name.strip().lower())].append(_r)
    vacc_dup_count = sum(1 for _g in _vr_groups.values() if len(_g) > 1)

    return render_template('admin/business_settings.html', settings=settings, blackouts=blackouts,
                           addon_blackouts=addon_blackouts,
                           dropoff_hours=dropoff_hours, pickup_hours=pickup_hours,
                           lunch_hours=lunch_hours,
                           boarding_days=_BOARDING_DAYS,
                           vacc_dup_count=vacc_dup_count)


@bp.route('/settings/hours-calendar')
@login_required
@admin_required
def hours_calendar():
    """Month-view calendar for date-specific drop-off / pick-up hour overrides."""
    from app.models import BoardingHoursOverride
    from datetime import date as _date, timedelta
    import json as _json
    import calendar as _cal

    # Which month to display (default = current month)
    try:
        year  = int(request.args.get('year',  _date.today().year))
        month = int(request.args.get('month', _date.today().month))
    except ValueError:
        year, month = _date.today().year, _date.today().month
    year  = max(2020, min(year,  2100))
    month = max(1,    min(month, 12))

    # Build prev/next month links
    prev_month = month - 1 or 12
    prev_year  = year - (1 if month == 1 else 0)
    next_month = (month % 12) + 1
    next_year  = year + (1 if month == 12 else 0)

    # Overrides for this month keyed by ISO date string
    first_day = _date(year, month, 1)
    last_day  = _date(year, month, _cal.monthrange(year, month)[1])
    overrides_q = BoardingHoursOverride.query.filter(
        BoardingHoursOverride.override_date >= first_day,
        BoardingHoursOverride.override_date <= last_day,
    ).all()
    overrides = {str(o.override_date): o for o in overrides_q}

    # Weekly defaults from facility_setting (for display in calendar cells)
    try:
        raw_do = get_setting('boarding_dropoff_hours')
        dropoff_defaults = _json.loads(raw_do) if raw_do and raw_do != '{}' else {}
    except Exception:
        dropoff_defaults = {}
    try:
        raw_pu = get_setting('boarding_pickup_hours')
        pickup_defaults = _json.loads(raw_pu) if raw_pu and raw_pu != '{}' else {}
    except Exception:
        pickup_defaults = {}

    _DAY_NAMES_CAL = ['monday','tuesday','wednesday','thursday','friday','saturday','sunday']
    _FALLBACK_DO   = ['07:00–18:00','07:00–18:00','07:00–18:00','07:00–18:00','07:00–18:00','07:00–11:00','15:00–18:00']
    _FALLBACK_PU   = ['07:00–18:00','07:00–18:00','07:00–18:00','07:00–18:00','07:00–18:00','17:00–18:00','15:00–18:00']

    def _fmt_window(cfg, fallback_list, dow):
        day_cfg = cfg.get(_DAY_NAMES_CAL[dow], {})
        if day_cfg.get('closed'):
            return 'Closed'
        o = day_cfg.get('open')
        c = day_cfg.get('close')
        if o and c:
            return f'{o}–{c}'
        return fallback_list[dow]

    # Build calendar weeks — list of weeks, each a list of (date, is_current_month)
    cal = _cal.Calendar(firstweekday=6)  # week starts Sunday
    weeks = []
    for week in cal.monthdatescalendar(year, month):
        weeks.append([(d, d.month == month) for d in week])

    return render_template('admin/hours_calendar.html',
        year=year, month=month,
        month_name=_date(year, month, 1).strftime('%B %Y'),
        weeks=weeks,
        overrides=overrides,
        dropoff_defaults=dropoff_defaults,
        pickup_defaults=pickup_defaults,
        fmt_window=_fmt_window,
        fallback_do=_FALLBACK_DO,
        fallback_pu=_FALLBACK_PU,
        today=_date.today(),
        prev_year=prev_year,  prev_month=prev_month,
        next_year=next_year,  next_month=next_month,
    )


@bp.route('/settings/hours-override', methods=['POST'])
@login_required
@admin_required
def set_hours_override():
    """Create or update a date-specific hours override."""
    from app.models import BoardingHoursOverride
    from datetime import date as _date
    data = request.get_json(silent=True) or {}
    try:
        override_date = _date.fromisoformat(data.get('date', ''))
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Invalid date.'}), 400

    rec = BoardingHoursOverride.query.filter_by(override_date=override_date).first()
    if rec is None:
        rec = BoardingHoursOverride(override_date=override_date)
        db.session.add(rec)

    rec.label          = (data.get('label') or '').strip() or None
    rec.dropoff_open   = data.get('dropoff_open')   or None
    rec.dropoff_close  = data.get('dropoff_close')  or None
    rec.dropoff_closed = bool(data.get('dropoff_closed'))
    rec.pickup_open    = data.get('pickup_open')    or None
    rec.pickup_close   = data.get('pickup_close')   or None
    rec.pickup_closed  = bool(data.get('pickup_closed'))
    rec.created_by     = current_user.id
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('hours_override.set', 'settings', rec.id, str(override_date),
              f'Hours override set for {override_date} by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    return jsonify({'ok': True, 'date': str(override_date)})


@bp.route('/settings/hours-override/<string:date_str>', methods=['DELETE'])
@login_required
@admin_required
def delete_hours_override(date_str):
    """Remove a date-specific hours override, reverting to weekly defaults."""
    from app.models import BoardingHoursOverride
    from datetime import date as _date
    try:
        override_date = _date.fromisoformat(date_str)
    except ValueError:
        return jsonify({'ok': False, 'error': 'Invalid date.'}), 400

    rec = BoardingHoursOverride.query.filter_by(override_date=override_date).first()
    if rec:
        db.session.delete(rec)
        db.session.commit()
    return jsonify({'ok': True})


@bp.route('/settings/vacc-duplicates')
@login_required
@admin_required
def vacc_duplicates():
    """List all pets with duplicate vaccination records for staff review."""
    from app.models import VaccinationRecord, Pet, User
    from collections import defaultdict

    records = (
        VaccinationRecord.query
        .join(Pet, Pet.id == VaccinationRecord.pet_id)
        .join(User, User.id == Pet.user_id)
        .order_by(
            VaccinationRecord.pet_id,
            VaccinationRecord.vaccine_name,
            VaccinationRecord.expiration_date.desc()
        )
        .all()
    )

    groups = defaultdict(list)
    for rec in records:
        key = (rec.pet_id, rec.vaccine_name.strip().lower())
        groups[key].append(rec)

    duplicate_groups = []
    for (pet_id, _), recs in groups.items():
        if len(recs) <= 1:
            continue
        recs_sorted = sorted(recs, key=lambda r: r.expiration_date, reverse=True)
        pet   = recs_sorted[0].pet
        owner = pet.owner if pet else None
        duplicate_groups.append({
            'pet':   pet,
            'owner': owner,
            'records': recs_sorted,  # index 0 = latest (suggested keep)
        })

    duplicate_groups.sort(key=lambda g: (
        g['owner'].last_name if g['owner'] else '',
        g['pet'].name        if g['pet']   else '',
    ))

    return render_template('admin/vacc_duplicates.html',
                           duplicate_groups=duplicate_groups,
                           total=len(duplicate_groups))


@bp.route('/settings/vacc-duplicates/delete/<int:record_id>', methods=['POST'])
@login_required
@admin_required
def delete_vacc_duplicate(record_id):
    """Delete a specific vaccination record."""
    from app.models import VaccinationRecord
    rec = VaccinationRecord.query.get_or_404(record_id)
    db.session.delete(rec)
    db.session.commit()
    flash(f'{rec.vaccine_name} record removed successfully.', 'success')
    return redirect(url_for('admin.vacc_duplicates'))


# Headless endpoint — called by Windows Task Scheduler monthly.
# Checks for duplicate vaccination records and SMS's staff if any found.
@bp.route('/settings/vacc-duplicates/scan', methods=['POST'])
def vacc_duplicates_scan():
    """Monthly scan: SMS staff if duplicate vaccination records exist."""
    from app.models import VaccinationRecord, Pet
    from collections import defaultdict

    secret = current_app.config.get('REMINDER_SECRET', '')
    if not secret or request.headers.get('X-Reminder-Secret') != secret:
        return {'ok': False, 'error': 'Unauthorized'}, 403

    records = VaccinationRecord.query.order_by(
        VaccinationRecord.pet_id,
        VaccinationRecord.vaccine_name,
        VaccinationRecord.expiration_date.desc()
    ).all()

    groups = defaultdict(list)
    for rec in records:
        key = (rec.pet_id, rec.vaccine_name.strip().lower())
        groups[key].append(rec)

    dup_count = sum(1 for recs in groups.values() if len(recs) > 1)
    pet_count = len([recs for recs in groups.values() if len(recs) > 1])

    if dup_count == 0:
        return {'ok': True, 'duplicates': 0, 'message': 'No duplicates found.'}

    # SMS staff
    try:
        from app.sms_service import _send
        domain = current_app.config.get('BUSINESS_DOMAIN', 'rufflife.app')
        body = (
            f"⚠️ Vaccination duplicate check: {dup_count} duplicate record(s) "
            f"found across {pet_count} pet(s).\n\n"
            f"Review and clean up at: https://{domain}/admin/settings/vacc-duplicates"
        )
        staff_phones = current_app.config.get('STAFF_ALERT_PHONES', [])
        for phone in staff_phones:
            _send(phone, body)
    except Exception as e:
        return {'ok': False, 'error': str(e)}, 500

    return {'ok': True, 'duplicates': dup_count, 'pets_affected': pet_count}


@bp.route('/settings/blackouts', methods=['POST'])
@login_required
@admin_required
def create_blackout():
    """Create a new blackout date range."""
    from app.models import BlackoutDate
    from datetime import date as _date
    data = request.get_json(silent=True) or {}
    try:
        start = _date.fromisoformat(data.get('start_date', ''))
        end   = _date.fromisoformat(data.get('end_date', ''))
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Invalid dates.'}), 400
    if end < start:
        return jsonify({'ok': False, 'error': 'End date must be on or after start date.'}), 400
    reason = (data.get('reason') or '').strip()[:255]
    bo = BlackoutDate(
        start_date = start,
        end_date   = end,
        reason     = reason or None,
        created_by = f'{current_user.first_name} {current_user.last_name}',
    )
    db.session.add(bo)
    db.session.commit()
    return jsonify({
        'ok': True, 'id': bo.id,
        'start_date': bo.start_date.isoformat(),
        'end_date':   bo.end_date.isoformat(),
        'reason':     bo.reason or '',
    })


@bp.route('/settings/blackouts/<int:bo_id>', methods=['DELETE'])
@login_required
@admin_required
def delete_blackout(bo_id):
    """Delete a blackout date range."""
    from app.models import BlackoutDate
    bo = BlackoutDate.query.get_or_404(bo_id)
    db.session.delete(bo)
    db.session.commit()
    return jsonify({'ok': True})


@bp.route('/settings/addon-blackouts', methods=['POST'])
@login_required
@admin_required
def create_addon_blackout():
    """Create a date range where add-ons are disabled in the customer portal."""
    from app.models import AddonBlackout
    from datetime import date as _date
    data = request.get_json(silent=True) or {}
    try:
        start = _date.fromisoformat(data.get('start_date', ''))
        end   = _date.fromisoformat(data.get('end_date', ''))
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Invalid dates.'}), 400
    if end < start:
        return jsonify({'ok': False, 'error': 'End date must be on or after start date.'}), 400
    label = (data.get('label') or '').strip()[:255]
    bo = AddonBlackout(
        start_date = start,
        end_date   = end,
        label      = label or None,
        created_by = f'{current_user.first_name} {current_user.last_name}',
    )
    db.session.add(bo)
    db.session.commit()
    return jsonify({
        'ok': True, 'id': bo.id,
        'start_date': bo.start_date.isoformat(),
        'end_date':   bo.end_date.isoformat(),
        'label':      bo.label or '',
    })


@bp.route('/settings/addon-blackouts/<int:bo_id>', methods=['DELETE'])
@login_required
@admin_required
def delete_addon_blackout(bo_id):
    """Delete an add-on blackout date range."""
    from app.models import AddonBlackout
    bo = AddonBlackout.query.get_or_404(bo_id)
    db.session.delete(bo)
    db.session.commit()
    return jsonify({'ok': True})


@bp.route('/settings/time-violations')
@login_required
@admin_required
def boarding_time_violations():
    """
    Return upcoming boardings whose check-in or check-out times fall outside
    the configured drop-off / pick-up windows.
    """
    from app.models import Boarding, Pet, User
    from app.settings_service import get_setting as _gs
    from datetime import date as _date, datetime as _dt
    import json as _json

    _DAY_NAMES = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

    # Load configured windows from DB
    try:
        dropoff_cfg = _json.loads(_gs('boarding_dropoff_hours') or '{}')
    except Exception:
        dropoff_cfg = {}
    try:
        pickup_cfg = _json.loads(_gs('boarding_pickup_hours') or '{}')
    except Exception:
        pickup_cfg = {}

    # Fallback windows if not configured
    _DEFAULT_DROPOFF = {
        0: ('07:00', '12:00'), 1: ('07:00', '12:00'), 2: ('07:00', '12:00'),
        3: ('07:00', '12:00'), 4: ('07:00', '12:00'), 5: ('07:00', '11:00'),
        6: ('15:00', '18:00'),
    }
    _DEFAULT_PICKUP = {
        0: ('13:30', '18:00'), 1: ('13:30', '18:00'), 2: ('13:30', '18:00'),
        3: ('13:30', '18:00'), 4: ('13:30', '18:00'), 5: ('16:00', '18:00'),
        6: ('15:00', '18:00'),
    }

    def _window(cfg, defaults, dow):
        day_name = _DAY_NAMES[dow]
        day_cfg  = cfg.get(day_name, {})
        if day_cfg.get('closed'):
            return None, None  # closed day — any time is technically wrong
        o = day_cfg.get('open')  or defaults[dow][0]
        c = day_cfg.get('close') or defaults[dow][1]
        return o, c

    def _outside(t_str, win_open, win_close):
        if not t_str:
            return False
        t = t_str[:5]
        return not (win_open <= t <= win_close)

    today = _date.today()
    boardings = (Boarding.query
        .filter(Boarding.check_in_date >= today)
        .filter(Boarding.check_in_date <= _date(2026, 12, 31))
        .filter(Boarding.status.notin_(['cancelled']))
        .order_by(Boarding.check_in_date.asc())
        .all())

    violations = []
    for b in boardings:
        try:
            ci_dow = _dt.strptime(str(b.check_in_date), '%Y-%m-%d').weekday()
            co_dow = _dt.strptime(str(b.check_out_date), '%Y-%m-%d').weekday()
        except Exception:
            continue

        do_open, do_close = _window(dropoff_cfg, _DEFAULT_DROPOFF, ci_dow)
        pu_open, pu_close = _window(pickup_cfg,  _DEFAULT_PICKUP,  co_dow)

        issues = []
        if do_open and do_close and _outside(b.check_in_time, do_open, do_close):
            issues.append({
                'field': 'checkin',
                'label': 'Drop-Off',
                'current': str(b.check_in_time or ''),
                'window':  f'{do_open}–{do_close}',
            })
        if pu_open and pu_close and _outside(b.check_out_time, pu_open, pu_close):
            issues.append({
                'field': 'checkout',
                'label': 'Pick-Up',
                'current': str(b.check_out_time or ''),
                'window':  f'{pu_open}–{pu_close}',
            })
        if not issues:
            continue

        pet   = b.pet
        owner = User.query.get(b.user_id)
        violations.append({
            'boarding_id':   b.id,
            'pet_name':      pet.name if pet else '—',
            'owner_name':    f'{owner.first_name} {owner.last_name}' if owner else '—',
            'owner_phone':   owner.phone if owner else '',
            'owner_user_id': owner.id if owner else None,
            'check_in_date':  str(b.check_in_date),
            'check_out_date': str(b.check_out_date),
            'issues': issues,
        })

    return jsonify(violations)


@bp.route('/boarding/<int:boarding_id>/update-time', methods=['POST'])
@login_required
@admin_required
def update_boarding_time(boarding_id):
    """Update check_in_time or check_out_time for a boarding record."""
    b    = Boarding.query.get_or_404(boarding_id)
    data = request.get_json(silent=True) or {}
    field    = data.get('field')   # 'checkin' or 'checkout'
    new_time = (data.get('time') or '').strip()

    if field not in ('checkin', 'checkout'):
        return jsonify({'ok': False, 'error': 'Invalid field.'}), 400

    # Validate HH:MM format
    import re as _re
    if not _re.match(r'^\d{2}:\d{2}$', new_time):
        return jsonify({'ok': False, 'error': 'Invalid time format.'}), 400

    if field == 'checkin':
        b.check_in_time = new_time
    else:
        b.check_out_time = new_time
    db.session.commit()

    try:
        from app.audit_service import audit
        label = 'drop-off' if field == 'checkin' else 'pick-up'
        audit('boarding.time.updated', 'boarding', b.id, f'Boarding #{b.id}',
              f'{label.capitalize()} time updated to {new_time} by {current_user.first_name} {current_user.last_name}')
    except Exception:
        pass

    return jsonify({'ok': True, 'time': new_time})


@bp.route('/settings/time-violations/<int:boarding_id>/sms', methods=['POST'])
@login_required
@admin_required
def time_violation_sms(boarding_id):
    """Send an SMS to the pet owner about a boarding time that needs adjustment."""
    from app.models import User
    from app.sms_service import _send

    b     = Boarding.query.get_or_404(boarding_id)
    owner = User.query.get(b.user_id)
    data  = request.get_json(silent=True) or {}
    body  = (data.get('message') or '').strip()

    if not owner or not owner.phone:
        return jsonify({'ok': False, 'error': 'No phone number on file for this owner.'}), 400
    if not body:
        return jsonify({'ok': False, 'error': 'Message body is required.'}), 400

    ok = _send(owner.phone, body, user_id=owner.id)
    if ok:
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'SMS send failed — check Twilio config.'}), 500


# ── Invoice Reconciliation ─────────────────────────────────────────────────

@bp.route('/settings/reconciliation')
@login_required
@admin_required
def invoice_reconciliation():
    """Invoice reconciliation dashboard."""
    return render_template('admin/reconciliation.html')


@bp.route('/settings/reconciliation/<section>')
@login_required
@admin_required
def reconciliation_section(section):
    """Return JSON data for a reconciliation card."""
    from app.models import Payment, DaycareAttendance
    from datetime import date as _date, datetime as _dt, timedelta as _td
    import json as _json

    today = _date.today()

    # ── 1. Aging Report ───────────────────────────────────────────────────
    if section == 'aging':
        payments = Payment.query.filter_by(status='outstanding').order_by(Payment.payment_date.asc()).all()
        rows = []
        for p in payments:
            age = (today - p.payment_date).days if p.payment_date else 0
            if   age <= 7:   bucket = '0–7 days'
            elif age <= 30:  bucket = '8–30 days'
            elif age <= 90:  bucket = '31–90 days'
            else:            bucket = '90+ days'
            owner = p.customer
            rows.append({
                'payment_id':   p.id,
                'customer_id':  p.customer_id,
                'owner':        f'{owner.first_name} {owner.last_name}' if owner else '—',
                'phone':        owner.phone if owner else '',
                'amount':       round(p.amount, 2),
                'payment_date': str(p.payment_date),
                'age_days':     age,
                'bucket':       bucket,
                'service_type': p.service_type or '—',
            })
        return jsonify(rows)

    # ── 2. Unbilled Completed Boardings ───────────────────────────────────
    if section == 'unbilled-boarding':
        from app.models import Pet
        boardings = (Boarding.query
            .filter_by(status='completed')
            .filter(Boarding.payment_id == None)
            .order_by(Boarding.check_out_date.desc())
            .all())
        rows = []
        for b in boardings:
            pet   = b.pet
            owner = User.query.get(b.user_id)
            days  = max((b.check_out_date - b.check_in_date).days, 1) if b.check_in_date and b.check_out_date else '?'
            rows.append({
                'boarding_id':    b.id,
                'pet':            pet.name if pet else '—',
                'owner':          f'{owner.first_name} {owner.last_name}' if owner else '—',
                'customer_id':    b.user_id,
                'check_in_date':  str(b.check_in_date),
                'check_out_date': str(b.check_out_date),
                'nights':         days,
            })
        return jsonify(rows)

    # ── 3. Unbilled Daycare Sessions ──────────────────────────────────────
    if section == 'unbilled-daycare':
        sessions = (DaycareAttendance.query
            .filter(DaycareAttendance.payment_id == None)
            .filter(DaycareAttendance.waived == False)
            .filter(DaycareAttendance.attendance_date < today)
            .order_by(DaycareAttendance.attendance_date.desc())
            .all())
        rows = []
        for s in sessions:
            enroll = s.enrollment
            pet    = enroll.pet if enroll else None
            owner  = User.query.get(enroll.user_id) if enroll else None
            rows.append({
                'attendance_id':    s.id,
                'pet':              pet.name if pet else '—',
                'owner':            f'{owner.first_name} {owner.last_name}' if owner else '—',
                'customer_id':      enroll.user_id if enroll else None,
                'attendance_date':  str(s.attendance_date),
                'status':           s.status or '—',
            })
        return jsonify(rows)

    # ── 4. Duplicate Outstanding Invoices ─────────────────────────────────
    if section == 'duplicates':
        from sqlalchemy import func
        dupes = (db.session.query(Payment.customer_id, func.count(Payment.id).label('cnt'),
                                  func.sum(Payment.amount).label('total'))
                 .filter_by(status='outstanding')
                 .group_by(Payment.customer_id)
                 .having(func.count(Payment.id) > 1)
                 .all())
        rows = []
        for d in dupes:
            owner = User.query.get(d.customer_id)
            pmts  = Payment.query.filter_by(customer_id=d.customer_id, status='outstanding').all()
            rows.append({
                'customer_id': d.customer_id,
                'owner':       f'{owner.first_name} {owner.last_name}' if owner else '—',
                'phone':       owner.phone if owner else '',
                'count':       d.cnt,
                'total':       round(float(d.total), 2),
                'invoices':    [{'id': p.id, 'amount': round(p.amount, 2),
                                 'date': str(p.payment_date), 'service': p.service_type or '—'}
                                for p in pmts],
            })
        return jsonify(rows)

    # ── 5. Revenue by Period ──────────────────────────────────────────────
    if section == 'revenue':
        start_str = request.args.get('start', str(today.replace(day=1)))
        end_str   = request.args.get('end',   str(today))
        try:
            start = _date.fromisoformat(start_str)
            end   = _date.fromisoformat(end_str)
        except ValueError:
            return jsonify({'error': 'Invalid dates'}), 400

        payments = (Payment.query
            .filter_by(status='paid')
            .filter(Payment.payment_date >= start)
            .filter(Payment.payment_date <= end)
            .all())

        by_type = {}
        for p in payments:
            svc = (p.service_type or 'other').lower()
            by_type.setdefault(svc, {'count': 0, 'total': 0.0})
            by_type[svc]['count'] += 1
            by_type[svc]['total'] += p.amount

        return jsonify({
            'start':    start_str,
            'end':      end_str,
            'total':    round(sum(p.amount for p in payments), 2),
            'count':    len(payments),
            'by_type':  {k: {'count': v['count'], 'total': round(v['total'], 2)}
                         for k, v in sorted(by_type.items())},
        })

    # ── 6. Expected vs Billed Discrepancies ───────────────────────────────
    if section == 'discrepancy':
        from app.rate_resolver import get_rates, get_pet_boarding_rate

        # Find completed boardings that have a payment, check expected vs billed
        boardings = (Boarding.query
            .filter_by(status='completed')
            .filter(Boarding.payment_id != None)
            .order_by(Boarding.check_out_date.desc())
            .limit(500)   # cap to avoid timeout
            .all())

        rows = []
        for b in boardings:
            owner = User.query.get(b.user_id)
            if not owner:
                continue
            try:
                siblings = Boarding.query.filter_by(
                    user_id=b.user_id,
                    check_in_date=b.check_in_date,
                    check_out_date=b.check_out_date,
                    status='completed'
                ).order_by(Boarding.pet_id.asc()).all()
                is_first = (not siblings) or siblings[0].pet_id == b.pet_id
                days = max((b.check_out_date - b.check_in_date).days, 1)
                rate = get_pet_boarding_rate(b.pet, owner, is_additional=not is_first)
                _, addon_cost = _parse_addons_from_notes(b.special_notes or '', structured_only=True)
                expected = round(rate * days + addon_cost, 2)
            except Exception:
                continue

            payment = Payment.query.get(b.payment_id)
            if not payment:
                continue

            # For shared payments (multi-pet), compare per-boarding expected only
            diff = round(expected - payment.amount, 2)
            if abs(diff) < 0.01:
                continue  # no discrepancy

            rows.append({
                'boarding_id':    b.id,
                'pet':            b.pet.name if b.pet else '—',
                'owner':          f'{owner.first_name} {owner.last_name}',
                'customer_id':    b.user_id,
                'check_in_date':  str(b.check_in_date),
                'check_out_date': str(b.check_out_date),
                'nights':         days,
                'rate':           rate,
                'addon':          addon_cost,
                'expected':       expected,
                'billed':         round(payment.amount, 2),
                'diff':           diff,
                'payment_id':     payment.id,
            })

        return jsonify(rows)

    return jsonify({'error': 'Unknown section'}), 404


@bp.route('/settings/reconciliation/sms', methods=['POST'])
@login_required
@admin_required
def reconciliation_sms():
    """Send a reconciliation reminder SMS to a customer."""
    from app.sms_service import _send
    data = request.get_json(silent=True) or {}
    customer_id = data.get('customer_id')
    body        = (data.get('message') or '').strip()

    owner = User.query.get(customer_id) if customer_id else None
    if not owner or not owner.phone:
        return jsonify({'ok': False, 'error': 'No phone number on file.'}), 400
    if not body:
        return jsonify({'ok': False, 'error': 'Message is required.'}), 400

    ok = _send(owner.phone, body, user_id=owner.id)
    return jsonify({'ok': ok, 'error': None if ok else 'SMS send failed.'})


# ============================================================================
# INVOICE REVAMP — snapshot-based invoices
# ============================================================================

def _generate_boarding_invoice(booking, generated_by_id=None):
    """
    Build a draft Invoice snapshot for a completed boarding.
    Rates, add-ons, and existing adjustments are captured at this moment
    and stored as JSON — not recalculated later.
    Returns the Invoice object (not yet committed — caller must commit).
    """
    from app.models import Invoice, InvoiceAdjustment
    from app.rate_resolver import get_pet_boarding_rate, get_rates
    import json

    # Idempotent — return existing invoice if already generated (skip voided)
    if booking.invoice and booking.invoice.status != 'void':
        return booking.invoice

    customer = booking.user
    pet      = booking.pet
    days     = _boarding_days(booking)

    # Additional-pet discount check — include active + completed so that
    # if pets are checked out separately, sibling detection still works.
    siblings = Boarding.query.filter_by(
        user_id        = booking.user_id,
        check_in_date  = booking.check_in_date,
        check_out_date = booking.check_out_date,
    ).filter(
        Boarding.status != 'cancelled',
    ).order_by(Boarding.pet_id.asc()).all()
    is_first = (not siblings) or siblings[0].pet_id == pet.id
    rate     = get_pet_boarding_rate(pet, customer, is_additional=not is_first)

    # Detect whether a custom rate was applied (pet-level or customer-level)
    has_pet_custom     = pet and getattr(pet, 'custom_boarding_rate', None) is not None
    has_cust_custom    = customer and (
        getattr(customer, 'custom_boarding_rate', None) is not None or
        (not is_first and getattr(customer, 'custom_boarding_rate_additional', None) is not None)
    )
    is_custom_rate = has_pet_custom or has_cust_custom

    line_items = []

    # Base boarding line
    base_amt   = rate * days
    rate_label = f'${rate:.2f}'.rstrip('0').rstrip('.')  # e.g. $45 or $42.50
    detail_parts = [f'{days} night{"s" if days != 1 else ""} @ {rate_label}/night']
    if is_custom_rate:
        detail_parts.append('custom rate')
    if not is_first:
        detail_parts.append('additional pet')
    line_items.append({
        'description': (f'Boarding — {booking.check_in_date.strftime("%b %d")} '
                        f'to {booking.check_out_date.strftime("%b %d, %Y")}'),
        'detail': ' · '.join(detail_parts),
        'amount': base_amt,
        'type':   'boarding',
    })

    # Add-ons — prefer special_notes; fall back to appointment notes.
    # Do NOT fall back if special_notes has an explicit empty 'Add-ons: ' marker,
    # which means staff intentionally cleared them on the boarding detail page.
    addons, _ = _parse_addons_from_notes(booking.special_notes or '', structured_only=True)
    _addons_explicitly_cleared = (
        booking.special_notes and
        'Add-ons:' in booking.special_notes and
        not addons
    )
    if not addons and not _addons_explicitly_cleared:
        try:
            from app.models import Appointment as _Appt, ServiceType as _ST
            _svc = _ST.query.filter(_ST.name.ilike('%boarding%')).first()
            if _svc:
                # Try exact date match first (happy path), then fall back to
                # most recent boarding appointment for this pet — handles cases
                # where staff changed the check-in date during approval.
                _a = (
                    _Appt.query.filter_by(
                        pet_id          = pet.id,
                        user_id         = customer.id,
                        service_type_id = _svc.id,
                        appointment_date= booking.check_in_date,
                    ).order_by(_Appt.id.desc()).first()
                    or
                    _Appt.query.filter_by(
                        pet_id          = pet.id,
                        user_id         = customer.id,
                        service_type_id = _svc.id,
                    ).order_by(_Appt.id.desc()).first()
                )
                if _a and _a.notes:
                    addons, _ = _parse_addons_from_notes(_a.notes)
        except Exception:
            pass

    # Price add-ons from configured rates (not the label string) so changes
    # in Business Settings are reflected on new invoices.
    rates = get_rates(customer)
    ADDON_RATE_MAP = {
        'spa bath + nail': ('addon_spa_bath_nails', 'Spa Bath + Nail Trim'),
        'spa bath':        ('addon_spa_bath',       'Spa Bath'),
        'nail trim':       ('addon_nail_trim',       'Nail Trim'),
        'nail':            ('addon_nail_trim',       'Nail Trim'),
    }
    for addon_name in addons:
        n = addon_name.lower()
        matched_key = None
        matched_label = addon_name
        # Longest match first so "spa bath + nail" wins over "spa bath"
        for kw, (rate_key, clean_label) in ADDON_RATE_MAP.items():
            if kw in n:
                matched_key   = rate_key
                matched_label = clean_label
                break
        if matched_key:
            addon_price = rates.get(matched_key, 0.0)
        else:
            addon_price = _parse_addon_price(addon_name)  # unknown addon — fall back
        if addon_price:
            price_tag    = f'${addon_price:.0f}' if addon_price == int(addon_price) else f'${addon_price:.2f}'
            line_items.append({
                'description': f'{matched_label} ({price_tag})',
                'detail':      '',
                'amount':      addon_price,
                'type':        'addon',
            })

    # Existing InvoiceAdjustment records (discounts / overrides / custom lines)
    adjs = InvoiceAdjustment.query.filter_by(customer_id=customer.id).filter(
        db.or_(
            InvoiceAdjustment.line_key == f'boarding_{booking.id}',
            db.and_(
                InvoiceAdjustment.adj_type == 'custom',
                db.or_(InvoiceAdjustment.service_type == 'boarding',
                       InvoiceAdjustment.service_type == None),
            ),
        )
    ).all()
    for adj in adjs:
        line_items.append({
            'description': adj.description,
            'detail':      'discount' if adj.amount < 0 else 'additional charge',
            'amount':      adj.amount,
            'type':        'adjustment',
        })

    subtotal = sum(i['amount'] for i in line_items)
    total    = max(0.0, subtotal)

    # Sequential invoice number
    last    = Invoice.query.order_by(Invoice.id.desc()).first()
    next_n  = (last.id + 1) if last else 1
    inv_num = f'INV-{next_n:04d}'

    invoice = Invoice(
        invoice_number = inv_num,
        customer_id    = customer.id,
        boarding_id    = booking.id,
        service_type   = 'boarding',
        line_items     = json.dumps(line_items),
        subtotal       = subtotal,
        total          = total,
        status         = 'draft',
        generated_by   = generated_by_id,
    )
    db.session.add(invoice)
    return invoice


def _collect_sibling_invoices(customer):
    """Resolve sibling_ids[] posted from the combined invoice view into live
    Invoice objects eligible for the same status change as the primary
    invoice — same customer, not already paid or void. Used to fan a
    send/void/pay action out across every pet's invoice for one stay,
    since each pet's boarding still generates its own Invoice row."""
    from app.models import Invoice
    siblings = []
    for sid in request.form.getlist('sibling_ids[]'):
        try:
            sib = Invoice.query.get(int(sid))
        except (ValueError, TypeError):
            continue
        if sib and sib.customer_id == customer.id and sib.status not in ('paid', 'void'):
            siblings.append(sib)
    return siblings


@bp.route('/invoices/search')
@login_required
@admin_required
def invoice_search():
    """Staff lookup — find an invoice by number, customer name, phone, or email."""
    from app.models import Invoice
    import re as _re

    q = (request.args.get('q') or '').strip()
    results = []

    if q:
        like     = f'%{q}%'
        num_part = _re.sub(r'[^0-9]', '', q)
        words    = q.split()

        conditions = [
            Invoice.invoice_number.ilike(like),
            User.phone.ilike(like),
            User.email.ilike(like),
        ]
        if num_part:
            conditions.append(Invoice.invoice_number.ilike(f'%{num_part}%'))

        if len(words) >= 2:
            # Multi-word query ("Kendall Hall") — match first+last name in either order
            w1, w2 = f'%{words[0]}%', f'%{words[-1]}%'
            conditions.append(db.and_(User.first_name.ilike(w1), User.last_name.ilike(w2)))
            conditions.append(db.and_(User.first_name.ilike(w2), User.last_name.ilike(w1)))
        else:
            conditions.append(User.first_name.ilike(like))
            conditions.append(User.last_name.ilike(like))

        results = (Invoice.query
            .join(User, Invoice.customer_id == User.id)
            .filter(db.or_(*conditions))
            .order_by(Invoice.generated_at.desc())
            .limit(100)
            .all())

    return render_template('admin/invoice_search.html', q=q, results=results)


@bp.route('/invoices/<int:inv_id>')
@login_required
@admin_required
def view_invoice(inv_id):
    from app.models import Invoice
    invoice = Invoice.query.get_or_404(inv_id)

    # Collect sibling invoices for the same multi-pet boarding stay.
    # A sibling is any non-void invoice whose boarding shares the same
    # customer + check-in + check-out dates as this invoice's boarding.
    sibling_invoices = []
    if invoice.boarding:
        b = invoice.boarding
        sib_boardings = Boarding.query.filter_by(
            user_id        = b.user_id,
            check_in_date  = b.check_in_date,
            check_out_date = b.check_out_date,
        ).filter(Boarding.status != 'cancelled').all()
        for sb in sib_boardings:
            if sb.invoice and sb.invoice.id != invoice.id and sb.invoice.status != 'void':
                sibling_invoices.append(sb.invoice)

    # Combined line items (primary first, then siblings sorted by pet name).
    # Tag each item with the invoice it actually belongs to — the edit form
    # must only submit rows owned by *this* invoice. Siblings are merged in
    # here for display/total purposes only; if their rows were ever posted
    # back through edit_invoice() they'd get permanently copied into this
    # invoice's own snapshot, which then duplicates again on every future
    # view (since siblings are always re-merged live).
    sibling_invoices.sort(key=lambda i: i.boarding.pet.name if i.boarding else '')
    all_items = [dict(i, invoice_id=invoice.id, invoice_number=invoice.invoice_number)
                 for i in invoice.items]
    all_pets       = [invoice.boarding.pet] if invoice.boarding else []
    combined_total = invoice.total
    sibling_total  = 0.0
    for sib in sibling_invoices:
        all_items += [dict(i, invoice_id=sib.id, invoice_number=sib.invoice_number)
                      for i in sib.items]
        combined_total += sib.total
        sibling_total  += sib.total
        if sib.boarding:
            all_pets.append(sib.boarding.pet)

    sibling_ids = [sib.id for sib in sibling_invoices]

    return render_template(
        'admin/invoice_view.html',
        invoice        = invoice,
        items          = all_items,
        combined_total = combined_total,
        sibling_total  = sibling_total,
        sibling_invoices = sibling_invoices,
        sibling_ids    = sibling_ids,
        all_pets       = all_pets,
    )


@bp.route('/invoices/<int:inv_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_invoice(inv_id):
    from app.models import Invoice
    import json
    invoice = Invoice.query.get_or_404(inv_id)
    if invoice.status == 'paid':
        flash('Cannot edit a paid invoice.', 'danger')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))

    descriptions = request.form.getlist('description[]')
    amounts      = request.form.getlist('amount[]')
    types        = request.form.getlist('type[]')

    items = []
    for i, desc in enumerate(descriptions):
        desc = desc.strip()
        if not desc:
            continue
        try:
            amt = float(amounts[i])
        except (ValueError, IndexError):
            continue
        t = types[i] if i < len(types) else 'custom'
        items.append({'description': desc, 'detail': '', 'amount': amt, 'type': t})

    # Add any new line from the "add line" form
    new_desc = (request.form.get('new_description') or '').strip()
    new_amt  = request.form.get('new_amount', '')
    if new_desc and new_amt:
        try:
            items.append({'description': new_desc, 'detail': '', 'amount': float(new_amt), 'type': 'custom'})
        except ValueError:
            pass

    subtotal         = sum(i['amount'] for i in items)
    invoice.line_items = json.dumps(items)
    invoice.subtotal   = subtotal
    invoice.total      = max(0.0, subtotal)
    if invoice.status == 'sent':
        invoice.status = 'draft'   # requires re-send after edit
    db.session.commit()

    try:
        from app.audit_service import audit
        audit('invoice.edited', 'invoice', invoice.id, invoice.invoice_number,
              f'Invoice {invoice.invoice_number} edited by {current_user.first_name} {current_user.last_name} — new total ${invoice.total:.2f}')
    except Exception: pass

    flash('Invoice updated.', 'success')
    return redirect(url_for('admin.view_invoice', inv_id=inv_id))


@bp.route('/invoices/<int:inv_id>/send', methods=['POST'])
@login_required
@admin_required
def send_invoice_new(inv_id):
    """Send the draft invoice (and any siblings for the same stay) via SMS
    and stamp a combined outstanding Payment record."""
    from app.models import Invoice, InvoiceToken, SmsMessage, Payment
    from app.sms_service import _normalize_phone
    import secrets

    invoice  = Invoice.query.get_or_404(inv_id)
    customer = invoice.customer

    if invoice.status == 'paid':
        flash('Invoice is already paid.', 'info')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))
    if invoice.status == 'void':
        flash('This invoice has been voided.', 'danger')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))

    all_invoices   = [invoice] + _collect_sibling_invoices(customer)
    combined_total = sum(inv.total for inv in all_invoices)
    inv_numbers    = ', '.join(inv.invoice_number for inv in all_invoices)

    # ── Create / update outstanding Payment record ────────────────────────
    existing_pay = None
    if invoice.boarding and invoice.boarding.payment_id:
        existing_pay = Payment.query.get(invoice.boarding.payment_id)

    if existing_pay:
        existing_pay.amount       = combined_total
        existing_pay.payment_date = datetime.now().date()
        existing_pay.notes        = f'Invoice {inv_numbers} sent via SMS (updated)'
        pay_record = existing_pay
    else:
        pay_record = Payment(
            customer_id    = customer.id,
            amount         = combined_total,
            payment_date   = datetime.now().date(),
            service_type   = 'Boarding',
            payment_method = 'Invoice',
            status         = 'outstanding',
            notes          = f'Invoice {inv_numbers} sent via SMS',
        )
        db.session.add(pay_record)
    db.session.flush()

    # Mark every invoice in the stay as sent and link its boarding to the payment
    for inv in all_invoices:
        inv.status  = 'sent'
        inv.sent_at = datetime.now()
        if inv.boarding:
            inv.boarding.payment_id = pay_record.id

    # Invoice token for customer link
    token_rec = InvoiceToken.query.filter_by(customer_id=customer.id).first()
    if not token_rec:
        token_rec = InvoiceToken(customer_id=customer.id, token=secrets.token_urlsafe(32))
        db.session.add(token_rec)
    token_rec.last_sent = datetime.now()
    db.session.flush()
    db.session.commit()

    # ── Send SMS ──────────────────────────────────────────────────────────
    if not customer.phone:
        flash(f'Invoice recorded (${combined_total:.2f} outstanding) — no phone number on file.', 'info')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))

    try:
        from twilio.rest import Client
        from app.settings_service import sms_enabled as _sms_ok, get_business_setting as _biz
        from app.sms_service import _normalize_phone
        if not _sms_ok('sms_invoice'):
            flash(f'Invoice recorded — SMS is currently disabled.', 'info')
            return redirect(url_for('admin.view_invoice', inv_id=inv_id))

        to_e164     = _normalize_phone(customer.phone)
        from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
        business    = _biz('business_name', 'Ruff Life Retreat')
        domain      = _biz('business_domain', 'rufflife.app')
        link        = f'https://{domain}/invoice/{token_rec.token}'

        _tpl = _biz_setting('sms_tpl_invoice')
        body = _tpl.format(
            first_name    = customer.first_name,
            invoice_type  = 'boarding',
            business_name = business,
            total         = f'{combined_total:.2f}',
            link          = link,
        )

        client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                         current_app.config.get('TWILIO_AUTH_TOKEN'))
        message = client.messages.create(body=body, from_=from_number, to=to_e164)

        log = SmsMessage(
            user_id     = customer.id,
            direction   = 'outbound',
            from_number = from_number,
            to_number   = to_e164,
            body        = body,
            twilio_sid  = message.sid,
            is_read     = True,
        )
        db.session.add(log)
        db.session.commit()

        try:
            from app.audit_service import audit
            audit('invoice.sent', 'invoice', invoice.id, invoice.invoice_number,
                  f'Invoice {inv_numbers} ${combined_total:.2f} sent via SMS by {current_user.first_name} {current_user.last_name}')
        except Exception: pass

        flash(f'Invoice sent to {customer.first_name} — ${combined_total:.2f} outstanding.', 'success')

    except Exception as e:
        current_app.logger.error(f'Invoice SMS failed for invoice {inv_id}: {e}')
        flash(f'Invoice recorded but SMS failed: {e}', 'warning')

    return redirect(url_for('admin.view_invoice', inv_id=inv_id))


@bp.route('/invoices/<int:inv_id>/pay', methods=['POST'])
@login_required
@admin_required
def pay_invoice(inv_id):
    """Collect payment and mark invoice (and any siblings) as paid."""
    from app.models import Invoice, Payment, SmsMessage
    invoice  = Invoice.query.get_or_404(inv_id)
    customer = invoice.customer
    method   = request.form.get('payment_method', 'card')

    if invoice.status == 'paid':
        flash('Invoice is already paid.', 'info')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))
    if invoice.status == 'void':
        flash('Cannot collect payment on a voided invoice.', 'danger')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))

    # Collect all invoices in this stay (primary + siblings passed from the form)
    all_invoices   = [invoice] + _collect_sibling_invoices(customer)
    combined_total = sum(inv.total for inv in all_invoices)
    # Zelle processing fee (once, on the combined total)
    if method.lower() == 'zelle':
        combined_total += 3.00

    inv_numbers = ', '.join(inv.invoice_number for inv in all_invoices)

    # Reuse an existing outstanding Payment or create a new one
    existing_pay = None
    if invoice.boarding and invoice.boarding.payment_id:
        existing_pay = Payment.query.get(invoice.boarding.payment_id)

    if existing_pay:
        existing_pay.status         = 'paid'
        existing_pay.payment_method = method
        existing_pay.amount         = round(combined_total, 2)
        existing_pay.payment_date   = datetime.now().date()
        existing_pay.notes          = (existing_pay.notes or '') + ' — paid'
        pay = existing_pay
    else:
        pay = Payment(
            customer_id    = customer.id,
            amount         = round(combined_total, 2),
            payment_date   = datetime.now().date(),
            payment_method = method,
            service_type   = 'Boarding',
            notes          = f'Invoice {inv_numbers} paid',
            status         = 'paid',
        )
        db.session.add(pay)
        db.session.flush()

    # Mark every invoice in the stay as paid and link its boarding to the payment
    for inv in all_invoices:
        inv.status         = 'paid'
        inv.paid_at        = datetime.now()
        inv.payment_method = method
        if inv.boarding:
            inv.boarding.payment_id = pay.id

    db.session.commit()

    try:
        from app.audit_service import audit
        audit('invoice.paid', 'invoice', invoice.id, invoice.invoice_number,
              f'Invoice {invoice.invoice_number} ${combined_total:.2f} paid via {method} — logged by {current_user.first_name} {current_user.last_name}')
    except Exception: pass

    # Receipt SMS
    try:
        from app.sms_service import _normalize_phone
        from app.settings_service import sms_enabled as _sms_ok, get_business_setting as _biz
        if customer.phone and _sms_ok('sms_receipt'):
            from twilio.rest import Client
            to_e164     = _normalize_phone(customer.phone)
            from_number = current_app.config.get('TWILIO_PHONE_NUMBER')
            business    = _biz('business_name', 'Ruff Life Retreat')
            body        = (f'Hi {customer.first_name}, we received your payment of '
                           f'${combined_total:.2f} for Invoice {invoice.invoice_number}. '
                           f'Thank you — {business}!')
            client  = Client(current_app.config.get('TWILIO_ACCOUNT_SID'),
                             current_app.config.get('TWILIO_AUTH_TOKEN'))
            msg     = client.messages.create(body=body, from_=from_number, to=to_e164)
            log     = SmsMessage(user_id=customer.id, direction='outbound',
                                 from_number=from_number, to_number=to_e164,
                                 body=body, twilio_sid=msg.sid, is_read=True)
            db.session.add(log)
            db.session.commit()
    except Exception as e:
        current_app.logger.error(f'Receipt SMS failed for invoice {inv_id}: {e}')

    flash(f'Invoice {invoice.invoice_number} marked paid — ${combined_total:.2f} via {method}.', 'success')
    return redirect(url_for('admin.view_invoice', inv_id=inv_id))


@bp.route('/invoices/<int:inv_id>/void', methods=['POST'])
@login_required
@admin_required
def void_invoice(inv_id):
    """Void a draft or sent invoice, and any siblings for the same stay."""
    from app.models import Invoice, Payment
    invoice  = Invoice.query.get_or_404(inv_id)
    customer = invoice.customer
    if invoice.status == 'paid':
        flash('Cannot void a paid invoice. Use an adjustment instead.', 'danger')
        return redirect(url_for('admin.view_invoice', inv_id=inv_id))

    reason       = (request.form.get('reason') or '').strip()
    all_invoices = [invoice] + _collect_sibling_invoices(customer)
    inv_numbers  = ', '.join(inv.invoice_number for inv in all_invoices)

    for inv in all_invoices:
        inv.status        = 'void'
        inv.voided_at      = datetime.now()
        inv.voided_reason  = reason or 'No reason given'

        # Cancel outstanding payment linked to this boarding (harmless if the
        # same shared Payment record gets hit once per sibling invoice)
        if inv.boarding and inv.boarding.payment_id:
            pay = Payment.query.get(inv.boarding.payment_id)
            if pay and pay.status == 'outstanding':
                pay.status = 'void'
            inv.boarding.payment_id = None

        # Detach the voided invoice from the boarding so a new one can be generated
        inv.boarding_id = None

    db.session.commit()

    try:
        from app.audit_service import audit
        audit('invoice.voided', 'invoice', invoice.id, invoice.invoice_number,
              f'Invoice {inv_numbers} voided by {current_user.first_name} {current_user.last_name}: {reason}')
    except Exception: pass

    flash(f'Invoice {inv_numbers} voided.', 'warning')
    return redirect(url_for('admin.customer_detail', customer_id=invoice.customer_id))


@bp.route('/invoices/generate-boarding', methods=['POST'])
@login_required
@admin_required
def generate_boarding_invoice():
    """Manually generate a draft invoice for a completed boarding that was missed."""
    bid      = request.form.get('boarding_id', type=int)
    booking  = Boarding.query.get_or_404(bid)
    if booking.status != 'completed':
        flash('Boarding must be marked completed first.', 'warning')
        return redirect(url_for('admin.boarding_detail', booking_id=bid))

    invoice = _generate_boarding_invoice(booking, generated_by_id=current_user.id)
    db.session.commit()
    flash(f'Draft invoice {invoice.invoice_number} created.', 'success')
    return redirect(url_for('admin.view_invoice', inv_id=invoice.id))
