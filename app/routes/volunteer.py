
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from datetime import datetime
from app.models import (
    db, Shift, Application, VolunteerProfile, Project, Organization,
    Notification
)

volunteer_bp = Blueprint('volunteer', __name__)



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
    total_hours = current_user.total_hours
    attended_count = sum(
        1 for a in applications if a.status == 'attended'
    )

    # Получаем профиль волонтёра
    volunteer_profile = VolunteerProfile.query.filter_by(
        user_id=current_user.id
    ).first()

    skills = []
    interests = []

    if volunteer_profile:
        if volunteer_profile.skills:
            skills = [
                item.strip().lower()
                for item in volunteer_profile.skills.split(';')
                if item.strip()
            ]

        if volunteer_profile.interests:
            interests = [
                item.strip().lower()
                for item in volunteer_profile.interests.split(';')
                if item.strip()
            ]

    # Проекты, на которые волонтёр уже записан
    applied_project_ids = {
        app.shift.project_id
        for app in applications
        if app.status != 'cancelled'
    }

    # Получаем открытые проекты проверенных организаций
    projects = Project.query.join(Organization).filter(
        Organization.is_verified.is_(True),
        Project.status.in_(['open', 'recruitment_open'])
    ).all()

    # Связь интересов с категориями проектов
    interest_categories = {
        'социальная помощь': ['социальное'],
        'помощь детям': ['дети'],
        'помощь пожилым людям': ['социальное'],
        'образование': ['дети', 'образование']
    }

    recommended_projects = []

    for project in projects:
        if project.id in applied_project_ids:
            continue

        category = (project.category or '').lower()
        project_text = (
            (project.title or '') + ' ' +
            (project.description or '') + ' ' +
            (project.category or '')
        ).lower()

        score = 0

        # Сопоставляем интересы с категориями
        for interest in interests:
            matching_categories = interest_categories.get(
                interest, [interest]
            )

            if any(item in category for item in matching_categories):
                score += 2
            elif interest in project_text:
                score += 1

        # Сопоставляем навыки с описанием проекта
        for skill in skills:
            if skill in project_text:
                score += 1

        if score > 0:
            recommended_projects.append((score, project))

    # Сначала проекты с наибольшим совпадением
    recommended_projects.sort(
        key=lambda item: (item[0], item[1].created_at),
        reverse=True
    )

    recommended_projects = [
        project for score, project in recommended_projects[:6]
    ]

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
    # Проверка роли волонтёра
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))
        
    shift = Shift.query.get_or_404(shift_id)
    # Проверяем, что организация верифицирована и проект открыт
    if not shift.project.organization.is_verified or shift.project.status != 'open':
        flash('Запись на этот проект сейчас недоступна.', 'danger')
        return redirect(url_for('main.project_detail', project_id=shift.project_id))

    existing_app = Application.query.filter_by(
        shift_id=shift.id,
        volunteer_id=current_user.id
    ).first()

    if existing_app and existing_app.status != 'cancelled':
        flash('Вы уже подали заявку на эту смену!', 'warning')
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    # Проверка возраста (FR-21)
    # Проверяем, указана ли дата рождения
    if current_user.birth_date is None or current_user.age is None:
        flash(
            'Для записи на смену сначала укажите дату рождения в профиле.',
            'warning'
        )
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    if current_user.age < shift.min_age:
        flash(
            f'Данный проект рассчитан на участников от {shift.min_age} лет. '
            f'Ваш возраст: {current_user.age}.',
            'danger'
        )
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    parent_consent = request.form.get('parent_consent') == 'on'

    if current_user.is_minor and not parent_consent:
        flash(
            'Для участников младше 18 лет обязательно согласие '
            'родителя/законного представителя!',
            'danger'
        )
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    if shift.available_places <= 0:
        flash(
            'К сожалению, на эту смену уже закончились места.',
            'warning'
        )
        return redirect(
            url_for('main.project_detail', project_id=shift.project_id)
        )

    new_app = Application(
        shift_id=shift.id,
        volunteer_id=current_user.id,
        status='pending',
        parent_consent_given=parent_consent,
        applied_at=datetime.utcnow()
    )

    db.session.add(new_app)
    db.session.commit()

    flash(
        'Заявка на смену успешно отправлена! '
        'Организатор рассмотрит ее в ближайшее время.',
        'success'
    )

    return redirect(url_for('volunteer.dashboard'))


@volunteer_bp.route('/cancel/<int:app_id>', methods=['POST'])
@login_required
def cancel_application(app_id):
    # Проверка роли волонтёра
    if current_user.role != 'volunteer':
        flash('Доступ разрешён только волонтёрам.', 'danger')
        return redirect(url_for('main.index'))
        
    application = Application.query.get_or_404(app_id)

    if application.volunteer_id != current_user.id:
        flash('Доступ запрещен.', 'danger')
        return redirect(url_for('volunteer.dashboard'))
    # Запрещаем отменять уже посещённую заявку
    if application.status == 'attended':
        flash('Нельзя отменить заявку, по которой уже отмечено посещение.', 'warning')
        return redirect(url_for('volunteer.dashboard'))
        
    application.status = 'cancelled'
    db.session.commit()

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
