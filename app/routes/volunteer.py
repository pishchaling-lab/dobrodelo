
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from datetime import datetime
from app.models import (
    db, Shift, Application, VolunteerProfile, Project, Organization,
    Notification
)
from app.services import VolunteerRuleError, VolunteerService

volunteer_bp = Blueprint('volunteer', __name__)
volunteer_service = VolunteerService()



@volunteer_bp.route('/dashboard')
@login_required
def dashboard():
    # Проверка роли волонтёра
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))

    applications = Application.query.filter_by(
        volunteer_id=current_user.id
    ).order_by(Application.applied_at.desc()).all()

    total_hours = current_user.total_hours
    attended_count = sum(
        1 for a in applications if a.status == 'attended'
    )

    # Получаем профиль волонтёра
    volunteer_profile = VolunteerProfile.query.filter_by(
        user_id=current_user.id
    ).first()

    # Получаем открытые проекты проверенных организаций
    projects = Project.query.join(Organization).filter(
        Organization.is_verified.is_(True),
        Project.status.in_(['open', 'recruitment_open'])
    ).all()

    recommended_projects = volunteer_service.recommend_projects(
        applications,
        projects,
        volunteer_profile,
    )

    return render_template(
        'volunteer/dashboard.html',
        applications=applications,
        total_hours=total_hours,
        attended_count=attended_count,
        recommended_projects=recommended_projects
    )


@volunteer_bp.route('/notifications')
@login_required
def notifications():
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))

    items = Notification.query.filter_by(
        recipient_id=current_user.id
    ).filter(
        Notification.type.like('shift_reminder:%')
    ).order_by(Notification.scheduled_at.asc()).all()

    reminders = []
    for item in items:
        shift_id = item.type.split(':', 1)[1]
        shift = Shift.query.get(shift_id)
        if shift:
            reminders.append((item, shift))

    return render_template(
        'volunteer/notifications.html',
        reminders=reminders
    )


@volunteer_bp.route('/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))

    notification = Notification.query.filter_by(
        id=notification_id,
        recipient_id=current_user.id
    ).first_or_404()

    if notification.type.startswith('shift_reminder:'):
        notification.status = 'read'
        notification.sent_at = datetime.utcnow()
        db.session.commit()

    return redirect(url_for('volunteer.notifications'))


@volunteer_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    volunteer_profile = VolunteerProfile.query.filter_by(
        user_id=current_user.id
    ).first()

    if not volunteer_profile:
        volunteer_profile = VolunteerProfile(
            user_id=current_user.id,
            city=current_user.city,
            birth_date=current_user.birth_date
        )
        db.session.add(volunteer_profile)
        db.session.commit()

    if request.method == 'POST':
        skills = request.form.getlist('skills')
        interests = request.form.getlist('interests')

        volunteer_profile.skills = ';'.join(skills) or None
        volunteer_profile.interests = ';'.join(interests) or None

        db.session.commit()

        flash('Интересы и навыки успешно сохранены!', 'success')
        return redirect(url_for('volunteer.profile'))

    return render_template(
        'volunteer/profile.html',
        volunteer_profile=volunteer_profile
    )


@volunteer_bp.route('/apply/<int:shift_id>', methods=['POST'])
@login_required
def apply_shift(shift_id):
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))

    shift = Shift.query.get_or_404(shift_id)
    parent_consent = request.form.get('parent_consent') == 'on'
    try:
        volunteer_service.apply(current_user, shift, parent_consent)
    except VolunteerRuleError as error:
        flash(str(error), error.category)
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    flash(
        'Заявка на смену успешно отправлена! '
        'Организатор рассмотрит ее в ближайшее время.',
        'success'
    )

    return redirect(url_for('volunteer.dashboard'))


@volunteer_bp.route('/cancel/<int:app_id>', methods=['POST'])
@login_required
def cancel_application(app_id):
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))

    application = Application.query.get_or_404(app_id)
    try:
        volunteer_service.cancel(current_user, application)
    except VolunteerRuleError as error:
        flash(str(error), error.category)
        return redirect(url_for('volunteer.dashboard'))

    flash('Запись на смену успешно отменена.', 'info')
    return redirect(url_for('volunteer.dashboard'))


@volunteer_bp.route('/certificate')
@login_required
def certificate():
    # Проверка роли волонтёра
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))
        
    completed_apps = Application.query.filter_by(
        volunteer_id=current_user.id,
        status='attended'
    ).all()

    return render_template(
        'volunteer/certificate.html',
        user=current_user,
        completed_apps=completed_apps,
        total_hours=current_user.total_hours
    )
