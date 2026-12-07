
import secrets
import calendar
from decimal import Decimal
from datetime import datetime, timedelta
from io import BytesIO

import qrcode

from flask import (
    Blueprint, render_template, redirect, url_for,
    flash, request, abort, send_file
)
from flask_login import login_required, current_user

from app.models import (
    db, Project, Shift, Application, Organization,
    Attendance, HoursRecord, VolunteerProfile, Notification
)


coordinator_bp = Blueprint('coordinator', __name__)


def check_coordinator():
    """Проверка роли организатора или администратора."""
    if current_user.role not in ['coordinator', 'admin']:
        abort(403)


def check_project_owner(project):
    """Проверка, принадлежит ли проект текущему пользователю."""
    if current_user.role == 'admin':
        return True

    organization = Organization.query.get(project.organization_id)

    return (
        organization is not None
        and organization.owner_id == current_user.id
    )


@coordinator_bp.route('/dashboard')
@login_required
def dashboard():
    check_coordinator()

    org = Organization.query.filter_by(
        owner_id=current_user.id
    ).first()

    if not org and current_user.role == 'admin':
        org = Organization.query.first()

    projects = (
        Project.query.filter_by(organization_id=org.id).all()
        if org else []
    )

    # Сбор общей статистики
    total_shifts = sum(len(project.shifts) for project in projects)

    all_shift_ids = [
        shift.id
        for project in projects
        for shift in project.shifts
    ]

    total_applications = (
        Application.query.filter(
            Application.shift_id.in_(all_shift_ids)
        ).count()
        if all_shift_ids else 0
    )

    pending_applications = (
        Application.query.filter(
            Application.shift_id.in_(all_shift_ids),
            Application.status == 'pending'
        ).count()
        if all_shift_ids else 0
    )

    return render_template(
        'coordinator/dashboard.html',
        org=org,
        projects=projects,
        total_shifts=total_shifts,
        total_applications=total_applications,
        pending_applications=pending_applications
    )


@coordinator_bp.route('/project/new', methods=['GET', 'POST'])
@login_required
def create_project():
    check_coordinator()

    org = Organization.query.filter_by(
        owner_id=current_user.id
    ).first()

    if not org:
        flash(
            'Сначала необходимо зарегистрировать профиль организации.',
            'warning'
        )
        return redirect(url_for('coordinator.dashboard'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        category = request.form.get('category', 'Экология')
        city = request.form.get('city', org.city).strip()
        address = request.form.get('address', '').strip()

        if not title or not description:
            flash(
                'Заполните название и описание проекта.',
                'warning'
            )
            return redirect(url_for('coordinator.create_project'))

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

        flash(
            f'Проект «{title}» успешно создан! Теперь добавьте смены.',
            'success'
        )

        return redirect(
            url_for('coordinator.create_shift', project_id=project.id)
        )

    categories = [
        'Животные',
        'Экология',
        'Социальное',
        'Дети',
        'Культура',
        'Спорт'
    ]

    return render_template(
        'coordinator/project_create.html',
        org=org,
        categories=categories
    )


@coordinator_bp.route('/project/<int:project_id>/status', methods=['POST'])
@login_required
def update_project_status(project_id):
    check_coordinator()
    project = Project.query.get_or_404(project_id)

    if not check_project_owner(project):
        abort(403)

    status = request.form.get('status')
    if status not in ['open', 'closed', 'completed', 'cancelled']:
        abort(400)

    project.status = status
    db.session.commit()
    flash('Статус проекта обновлён.', 'success')
    return redirect(url_for('coordinator.dashboard'))


@coordinator_bp.route(
    '/project/<int:project_id>/shift/new',
    methods=['GET', 'POST']
)
@login_required
def create_shift(project_id):
    check_coordinator()

    project = Project.query.get_or_404(project_id)

    if not check_project_owner(project):
        abort(403)

    if request.method == 'POST':
        try:
            date_str = request.form.get('date', '')
            start_time = request.form.get('start_time', '10:00')
            end_time = request.form.get('end_time', '14:00')
            location = request.form.get('location', project.address)

            # Проверка числовых полей
            max_volunteers = int(
                request.form.get('max_volunteers', 10)
            )
            hours = float(request.form.get('hours', 4.0))
            min_age = int(request.form.get('min_age', 14))

            first_date = datetime.strptime(
                date_str, '%Y-%m-%d'
            ).date()

            repeat_type = request.form.get('repeat_type', 'none')
            repeat_until_str = request.form.get('repeat_until')
            repeat_interval = int(
                request.form.get('repeat_interval', 1)
            )

            if max_volunteers < 1 or hours <= 0 or min_age < 0:
                raise ValueError('Некорректные числовые значения.')

            if repeat_interval < 1:
                raise ValueError('Интервал должен быть не меньше 1.')

            if repeat_type not in [
                'none', 'daily', 'every_days',
                'weekly', 'monthly'
            ]:
                raise ValueError('Неизвестный тип повторения.')

            shift_dates = [first_date]

            if repeat_type != 'none':
                if not repeat_until_str:
                    flash(
                        'Укажите дату окончания повторения.',
                        'warning'
                    )
                    return redirect(
                        url_for(
                            'coordinator.create_shift',
                            project_id=project.id
                        )
                    )

                repeat_until = datetime.strptime(
                    repeat_until_str, '%Y-%m-%d'
                ).date()

                if repeat_until < first_date:
                    flash(
                        'Дата окончания не может быть раньше первой смены.',
                        'warning'
                    )
                    return redirect(
                        url_for(
                            'coordinator.create_shift',
                            project_id=project.id
                        )
                    )

                if repeat_type == 'daily':
                    repeat_interval = 1

                elif repeat_type == 'weekly':
                    repeat_interval = 7

                current_date = first_date

                while True:
                    if repeat_type in [
                        'daily', 'every_days', 'weekly'
                    ]:
                        current_date += timedelta(
                            days=repeat_interval
                        )

                    elif repeat_type == 'monthly':
                        month_index = (
                            current_date.month - 1 + repeat_interval
                        )

                        year = (
                            current_date.year + month_index // 12
                        )

                        month = month_index % 12 + 1

                        last_day = calendar.monthrange(
                            year, month
                        )[1]

                        day = min(first_date.day, last_day)

                        current_date = current_date.replace(
                            year=year,
                            month=month,
                            day=day
                        )

                    if current_date > repeat_until:
                        break

                    shift_dates.append(current_date)

            # Создание смен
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

            flash(
                'Проверьте правильность введённых данных.',
                'danger'
            )

            return redirect(
                url_for(
                    'coordinator.create_shift',
                    project_id=project.id
                )
            )

    return render_template(
        'coordinator/shift_create.html',
        project=project
    )


@coordinator_bp.route('/shift/<int:shift_id>/applications')
@login_required
def shift_applications(shift_id):
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)

    if not check_project_owner(shift.project):
        abort(403)

    applications = Application.query.filter_by(
        shift_id=shift.id
    ).all()

    return render_template(
        'coordinator/shift_applications.html',
        shift=shift,
        applications=applications
    )


@coordinator_bp.route(
    '/application/<int:app_id>/status/<string:new_status>',
    methods=['POST']
)
@login_required
def update_application_status(app_id, new_status):
    check_coordinator()

    application = Application.query.get_or_404(app_id)

    if not check_project_owner(application.shift.project):
        abort(403)

    if new_status not in ['approved', 'rejected', 'cancelled']:
        abort(400)

    # Проверяем количество одобренных заявок
    if (
        new_status == 'approved'
        and application.status != 'approved'
    ):
        approved_count = Application.query.filter(
            Application.shift_id == application.shift_id,
            Application.status.in_(['approved', 'attended'])
        ).count()

        if approved_count >= application.shift.max_volunteers:
            flash(
                'Лимит волонтёров на эту смену уже достигнут.',
                'warning'
            )

            return redirect(
                url_for(
                    'coordinator.shift_applications',
                    shift_id=application.shift_id
                )
            )

    application.status = new_status
    if new_status == 'approved':
        reminder_type = f'shift_reminder:{application.shift_id}'
        reminder = Notification.query.filter_by(
            recipient_id=application.volunteer_id,
            type=reminder_type
        ).first()

        if application.shift.date >= datetime.utcnow().date():
            reminder_date = application.shift.date - timedelta(days=1)
            if reminder:
                reminder.status = 'pending'
                reminder.sent_at = None
                reminder.scheduled_at = datetime.combine(
                    reminder_date,
                    datetime.min.time()
                )
            else:
                reminder = Notification(
                    recipient_id=application.volunteer_id,
                    type=reminder_type,
                    channel='in_app',
                    scheduled_at=datetime.combine(
                        reminder_date,
                        datetime.min.time()
                    ),
                    status='pending'
                )
                db.session.add(reminder)

    db.session.commit()

    flash(
        f'Статус заявки изменён на: {new_status}.',
        'info'
    )

    return redirect(
        url_for(
            'coordinator.shift_applications',
            shift_id=application.shift_id
        )
    )


@coordinator_bp.route(
    '/shift/<int:shift_id>/attendance',
    methods=['GET', 'POST']
)
@login_required
def shift_attendance(shift_id):
    """
    Отметка явки и автоматический учёт волонтёрских часов.
    """
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)

    if not check_project_owner(shift.project):
        abort(403)

    applications = Application.query.filter_by(
        shift_id=shift.id
    ).all()

    if request.method == 'POST':
        for application in applications:
            attendance_status = request.form.get(
                f'attendance_{application.id}'
            )

            if attendance_status == 'attended':
                application.status = 'attended'
                application.hours_awarded = shift.hours

            elif attendance_status == 'no_show':
                application.status = 'no_show'
                application.hours_awarded = 0.0

        db.session.commit()

        flash(
            'Явка успешно отмечена! Часы автоматически зачислены.',
            'success'
        )

        return redirect(url_for('coordinator.dashboard'))

    return render_template(
        'coordinator/shift_attendance.html',
        shift=shift,
        applications=applications
    )


@coordinator_bp.route('/reports')
@login_required
def reports():
    """
    Отчёт для грантодателей и партнёров.
    """
    check_coordinator()

    org = Organization.query.filter_by(
        owner_id=current_user.id
    ).first()

    if not org and current_user.role == 'admin':
        org = Organization.query.first()

    projects = (
        Project.query.filter_by(organization_id=org.id).all()
        if org else []
    )

    project_ids = [project.id for project in projects]

    shifts = (
        Shift.query.filter(
            Shift.project_id.in_(project_ids)
        ).all()
        if project_ids else []
    )

    shift_ids = [shift.id for shift in shifts]

    all_apps = (
        Application.query.filter(
            Application.shift_id.in_(shift_ids)
        ).all()
        if shift_ids else []
    )

    attended_apps = [
        application
        for application in all_apps
        if application.status == 'attended'
    ]

    total_hours_granted = sum(
        application.hours_awarded or 0
        for application in attended_apps
    )

    unique_volunteers = len(
        set(
            application.volunteer_id
            for application in attended_apps
        )
    )

    turnout_rate = (
        len(attended_apps) / len(all_apps) * 100
        if all_apps else 0
    )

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

    return render_template(
        'coordinator/reports.html',
        report=report_data,
        projects=projects
    )


@coordinator_bp.route('/shift/<int:shift_id>/qr')
@login_required
def shift_qr(shift_id):
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)

    if not check_project_owner(shift.project):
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
    shift = Shift.query.filter_by(
        qr_token=token
    ).first_or_404()

    application = Application.query.filter_by(
        shift_id=shift.id,
        volunteer_id=current_user.id
    ).first()

    if not application:
        abort(403)

    if application.status not in ['approved', 'attended']:
        flash(
            'Для этой смены нет подтверждённой заявки.',
            'warning'
        )
        return redirect(url_for('main.index'))

    profile = VolunteerProfile.query.filter_by(
        user_id=current_user.id
    ).first()

    if not profile:
        flash(
            'Профиль волонтёра не найден.',
            'danger'
        )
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
    attendance.marked_by_id = None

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

    flash(
        'Посещение успешно подтверждено! Часы начислены.',
        'success'
    )

    return redirect(url_for('main.index'))


@coordinator_bp.route('/shift/<int:shift_id>/qr/image')
@login_required
def shift_qr_image(shift_id):
    check_coordinator()

    shift = Shift.query.get_or_404(shift_id)

    if not check_project_owner(shift.project):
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
