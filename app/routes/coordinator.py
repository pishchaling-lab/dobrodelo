import secrets
from decimal import Decimal
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, send_file
from flask_login import login_required, current_user
from datetime import datetime, timedelta
from app.models import (
    db, Project, Shift, Application, Organization,
    Attendance, HoursRecord, VolunteerProfile
)
from io import BytesIO
import qrcode

coordinator_bp = Blueprint('coordinator', __name__)

def check_coordinator():
    if current_user.role not in ['coordinator', 'admin']:
        abort(403)

@coordinator_bp.route('/dashboard')
@login_required
def dashboard():
    check_coordinator()
    org = Organization.query.filter_by(owner_id=current_user.id).first()
    if not org and current_user.role == 'admin':
        org = Organization.query.first()

    projects = Project.query.filter_by(organization_id=org.id).all() if org else []

    # Сбор общей статистики
    total_shifts = sum(len(p.shifts) for p in projects)
    all_shift_ids = [s.id for p in projects for s in p.shifts]
    total_applications = Application.query.filter(Application.shift_id.in_(all_shift_ids)).count() if all_shift_ids else 0
    pending_applications = Application.query.filter(
        Application.shift_id.in_(all_shift_ids),
        Application.status == 'pending'
    ).count() if all_shift_ids else 0

    return render_template('coordinator/dashboard.html',
                           org=org,
                           projects=projects,
                           total_shifts=total_shifts,
                           total_applications=total_applications,
                           pending_applications=pending_applications)

@coordinator_bp.route('/project/new', methods=['GET', 'POST'])
@login_required
def create_project():
    check_coordinator()
    org = Organization.query.filter_by(owner_id=current_user.id).first()
    if not org:
        flash('Сначала необходимо зарегистрировать профиль организации.', 'warning')
        return redirect(url_for('coordinator.dashboard'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        category = request.form.get('category', 'Экология')
        city = request.form.get('city', org.city).strip()
        address = request.form.get('address', '').strip()

        project = Project(
            organization_id=org.id,
            title=title,
            description=description,
            category=category,
            city=city,
            address=address,
            status='open'
        )
        db.session.add(project)
        db.session.commit()
        flash(f'Проект «{title}» успешно создан! Теперь добавьте смены.', 'success')
        return redirect(url_for('coordinator.create_shift', project_id=project.id))

    categories = ['Животные', 'Экология', 'Социальное', 'Дети', 'Культура', 'Спорт']
    return render_template('coordinator/project_create.html', org=org, categories=categories)

@coordinator_bp.route('/project/<int:project_id>/shift/new', methods=['GET', 'POST'])
@login_required
def create_shift(project_id):
    check_coordinator()
    project = Project.query.get_or_404(project_id)

    org = Organization.query.get_or_404(project.organization_id)

    if current_user.role != 'admin' and org.owner_id != current_user.id:
        abort(403)

    if request.method == 'POST':
        try:
            date_str = request.form.get('date')
            start_time = request.form.get('start_time', '10:00')
            end_time = request.form.get('end_time', '14:00')
            location = request.form.get('location', project.address)
            max_volunteers = int(request.form.get('max_volunteers', 10))
            hours = float(request.form.get('hours', 4.0))
            min_age = int(request.form.get('min_age', 14))

            first_date = datetime.strptime(date_str, '%Y-%m-%d').date()

            repeat_weekly = request.form.get('repeat_weekly') == 'on'
            repeat_until_str = request.form.get('repeat_until')

            if repeat_weekly:
                if not repeat_until_str:
                    flash('Укажите дату окончания повторения смен.', 'warning')
                    return redirect(url_for(
                        'coordinator.create_shift',
                        project_id=project.id
                    ))

                repeat_until = datetime.strptime(
                    repeat_until_str, '%Y-%m-%d'
                ).date()

                if repeat_until < first_date:
                    flash('Дата окончания не может быть раньше первой смены.', 'warning')
                    return redirect(url_for(
                        'coordinator.create_shift',
                        project_id=project.id
                    ))

                shift_dates = []
                current_date = first_date

                while current_date <= repeat_until:
                    shift_dates.append(current_date)
                    current_date += timedelta(days=7)
            else:
                shift_dates = [first_date]

            for shift_date in shift_dates:
                shift = Shift(
                    project_id=project.id,
                    date=shift_date,
                    start_time=start_time,
                    end_time=end_time,
                    location=location,
                    max_volunteers=max_volunteers,
                    hours=hours,
                    min_age=min_age
                )
                db.session.add(shift)

            db.session.commit()

            flash(
                f'Успешно создано смен: {len(shift_dates)}.',
                'success'
            )

            return redirect(url_for('coordinator.dashboard'))

        except ValueError:
            db.session.rollback()
            flash('Проверьте правильность введённых данных.', 'danger')
            return redirect(url_for(
                'coordinator.create_shift',
                project_id=project.id
            ))

    return render_template(
        'coordinator/shift_create.html',
        project=project
    )
    
@coordinator_bp.route('/shift/<int:shift_id>/applications')
@login_required
def shift_applications(shift_id):
    check_coordinator()
    shift = Shift.query.get_or_404(shift_id)
    applications = Application.query.filter_by(shift_id=shift.id).all()
    return render_template('coordinator/shift_applications.html', shift=shift, applications=applications)

@coordinator_bp.route('/application/<int:app_id>/status/<string:new_status>', methods=['POST'])
@login_required
def update_application_status(app_id, new_status):
    check_coordinator()
    application = Application.query.get_or_404(app_id)
    if new_status in ['approved', 'rejected', 'cancelled']:
        application.status = new_status
        db.session.commit()
        flash(f'Статус заявки изменен на: {new_status}.', 'info')
    return redirect(url_for('coordinator.shift_applications', shift_id=application.shift_id))

@coordinator_bp.route('/shift/<int:shift_id>/attendance', methods=['GET', 'POST'])
@login_required
def shift_attendance(shift_id):
    """
    Отметка явки (FR-20) и автоматический учет волонтерских часов (FR-28).
    """
    check_coordinator()
    shift = Shift.query.get_or_404(shift_id)
    applications = Application.query.filter_by(shift_id=shift.id).all()

    if request.method == 'POST':
        for app in applications:
            attendance_status = request.form.get(f'attendance_{app.id}')
            if attendance_status == 'attended':
                app.status = 'attended'
                app.hours_awarded = shift.hours  # Начисление подтвержденных часов
            elif attendance_status == 'no_show':
                app.status = 'no_show'
                app.hours_awarded = 0.0

        db.session.commit()
        flash('Явка успешно отмечена! Часы автоматически зачислены в профили волонтеров.', 'success')
        return redirect(url_for('coordinator.dashboard'))

    return render_template('coordinator/shift_attendance.html', shift=shift, applications=applications)

@coordinator_bp.route('/reports')
@login_required
def reports():
    """
    Отчет для грантодателей и партнеров за 1 клик (FR-35, BG-4).
    """
    check_coordinator()
    org = Organization.query.filter_by(owner_id=current_user.id).first()
    if not org and current_user.role == 'admin':
        org = Organization.query.first()

    projects = Project.query.filter_by(organization_id=org.id).all() if org else []
    project_ids = [p.id for p in projects]
    shifts = Shift.query.filter(Shift.project_id.in_(project_ids)).all() if project_ids else []
    shift_ids = [s.id for s in shifts]

    all_apps = Application.query.filter(Application.shift_id.in_(shift_ids)).all() if shift_ids else []
    attended_apps = [a for a in all_apps if a.status == 'attended']
    total_hours_granted = sum(a.hours_awarded or 0 for a in attended_apps)
    unique_volunteers = len(set(a.volunteer_id for a in attended_apps))

    turnout_rate = (len(attended_apps) / len(all_apps) * 100) if all_apps else 0

    report_data = {
        'org_name': org.name if org else 'Все организации',
        'projects_count': len(projects),
        'shifts_count': len(shifts),
        'total_applications': len(all_apps),
        'attended_count': len(attended_apps),
        'total_hours': total_hours_granted,
        'unique_volunteers': unique_volunteers,
        'turnout_rate': round(turnout_rate, 1)
    }

    return render_template('coordinator/reports.html', report=report_data, projects=projects)

@coordinator_bp.route('/shift/<int:shift_id>/qr')
@login_required
def shift_qr(shift_id):
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)
    project = Project.query.get_or_404(shift.project_id)
    org = Organization.query.get_or_404(project.organization_id)

    if current_user.role != 'admin' and org.owner_id != current_user.id:
        abort(403)

    # Создаём токен только при первом открытии QR-страницы
    if not shift.qr_token:
        shift.qr_token = secrets.token_urlsafe(32)
        db.session.commit()

    confirmation_url = url_for(
        'coordinator.confirm_attendance_qr',
        token=shift.qr_token,
        _external=True
    )

    return render_template(
        'coordinator/shift_qr.html',
        shift=shift,
        confirmation_url=confirmation_url
    )



@coordinator_bp.route('/attendance/confirm/<token>')
@login_required
def confirm_attendance_qr(token):
    shift = Shift.query.filter_by(qr_token=token).first_or_404()

    application = Application.query.filter_by(
        shift_id=shift.id,
        volunteer_id=current_user.id
    ).first()

    if not application:
        abort(403)

    if application.status not in ['approved', 'attended']:
        flash('Для этой смены нет подтверждённой заявки.', 'warning')
        return redirect(url_for('main.index'))

    profile = VolunteerProfile.query.filter_by(
        user_id=current_user.id
    ).first()

    if not profile:
        flash('Профиль волонтёра не найден.', 'danger')
        return redirect(url_for('main.index'))

    attendance = Attendance.query.filter_by(
        application_id=application.id
    ).first()

    if not attendance:
        attendance = Attendance(
            application_id=application.id
        )
        db.session.add(attendance)
        db.session.flush()

    # Подтверждаем посещение, если оно ещё не подтверждено
    if attendance.status != 'confirmed':
        attendance.confirm()

    attendance.method = 'qr'

    # QR-подтверждение выполняет сам волонтёр,
    # поэтому marked_by_id остаётся пустым
    attendance.marked_by_id = None

    # Меняем статус заявки
    application.status = 'attended'
    application.hours_awarded = shift.hours

    # Начисляем часы только один раз
    hours_record = HoursRecord.query.filter_by(
        attendance_id=attendance.id
    ).first()

    if not hours_record:
        hours_record = HoursRecord(
            profile_id=profile.id,
            attendance_id=attendance.id,
            hours=Decimal(str(shift.hours))
        )
        db.session.add(hours_record)

    db.session.commit()

    flash('Посещение успешно подтверждено! Часы начислены.', 'success')
    return redirect(url_for('main.index'))


@coordinator_bp.route('/shift/<int:shift_id>/qr/image')
@login_required
def shift_qr_image(shift_id):
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)
    project = Project.query.get_or_404(shift.project_id)
    org = Organization.query.get_or_404(project.organization_id)

    if current_user.role != 'admin' and org.owner_id != current_user.id:
        abort(403)

    if not shift.qr_token:
        abort(404)

    confirmation_url = url_for(
        'coordinator.confirm_attendance_qr',
        token=shift.qr_token,
        _external=True
    )

    qr_image = qrcode.make(confirmation_url)

    image_buffer = BytesIO()
    qr_image.save(image_buffer, format='PNG')
    image_buffer.seek(0)

    return send_file(
        image_buffer,
        mimetype='image/png'
    )