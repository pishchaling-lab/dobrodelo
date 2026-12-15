"""Сервисный слой: бизнес-правила, не связанные с HTTP-ответами Flask."""

from datetime import datetime

from app.models import (
    Application,
    Organization,
    Shift,
    User,
    VolunteerProfile,
    db,
)


class AuthenticationService:
    """Создаёт и находит пользователей вместе с их профильными данными."""

    def __init__(self, session=None):
        self.session = session or db.session

    def authenticate(self, email, password):
        """Возвращает пользователя при верном пароле, иначе None."""
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            return user
        return None

    def register(
        self,
        *,
        email,
        password,
        full_name,
        role,
        city,
        birth_date,
        phone,
        organization_name=None,
    ):
        """Создаёт пользователя и связанный профиль или организацию."""
        if role not in ('volunteer', 'coordinator'):
            raise ValueError('Выбрана недопустимая роль.')

        if User.query.filter_by(email=email).first():
            raise ValueError('Пользователь с таким email уже существует.')

        user = User(
            email=email,
            full_name=full_name,
            role=role,
            city=city,
            birth_date=birth_date,
            phone=phone,
        )
        user.set_password(password)
        self.session.add(user)
        self.session.flush()

        if role == 'volunteer':
            self.session.add(
                VolunteerProfile(
                    user_id=user.id,
                    city=city,
                    birth_date=birth_date,
                    no_show_count=0,
                )
            )
        else:
            self.session.add(
                Organization(
                    name=organization_name or f'Организация {full_name}',
                    city=city,
                    contact_email=email,
                    contact_phone=phone,
                    owner_id=user.id,
                    is_verified=False,
                )
            )

        self.session.commit()
        return user


class VolunteerRuleError(ValueError):
    """Нарушение правила при записи или отмене волонтёрской заявки."""

    def __init__(self, message, category='warning'):
        super().__init__(message)
        self.category = category


class VolunteerService:
    """Выполняет операции волонтёра и проверяет их бизнес-ограничения."""

    def __init__(self, session=None):
        self.session = session or db.session

    def apply(self, volunteer, shift, parent_consent):
        """Создаёт заявку, если волонтёр удовлетворяет условиям смены."""
        if volunteer.role != 'volunteer':
            raise VolunteerRuleError(
                'Доступ разрешён только волонтёрам.', 'danger'
            )

        if not shift.project.organization.is_verified or shift.project.status != 'open':
            raise VolunteerRuleError(
                'Запись на этот проект сейчас недоступна.', 'danger'
            )

        existing = Application.query.filter_by(
            shift_id=shift.id,
            volunteer_id=volunteer.id,
        ).first()
        if existing and existing.status != 'cancelled':
            raise VolunteerRuleError(
                'Вы уже подали заявку на эту смену!', 'warning'
            )

        if volunteer.birth_date is None or volunteer.age is None:
            raise VolunteerRuleError(
                'Для записи на смену сначала укажите дату рождения в профиле.',
                'warning',
            )

        if volunteer.age < shift.min_age:
            raise VolunteerRuleError(
                f'Данный проект рассчитан на участников от {shift.min_age} лет. '
                f'Ваш возраст: {volunteer.age}.',
                'danger',
            )

        if volunteer.is_minor and not parent_consent:
            raise VolunteerRuleError(
                'Для участников младше 18 лет обязательно согласие '
                'родителя/законного представителя!',
                'danger',
            )

        if shift.available_places <= 0:
            raise VolunteerRuleError(
                'К сожалению, на эту смену уже закончились места.', 'warning'
            )

        application = Application(
            shift_id=shift.id,
            volunteer_id=volunteer.id,
            status='pending',
            parent_consent_given=parent_consent,
            applied_at=datetime.utcnow(),
        )
        self.session.add(application)
        self.session.commit()
        return application

    def cancel(self, volunteer, application):
        """Отменяет собственную заявку, если посещение ещё не отмечено."""
        if volunteer.role != 'volunteer':
            raise VolunteerRuleError(
                'Доступ разрешён только волонтёрам.', 'danger'
            )
        if application.volunteer_id != volunteer.id:
            raise VolunteerRuleError('Доступ запрещен.', 'danger')
        if application.status == 'attended':
            raise VolunteerRuleError(
                'Нельзя отменить заявку, по которой уже отмечено посещение.',
                'warning',
            )

        application.status = 'cancelled'
        self.session.commit()

    def recommend_projects(self, applications, projects, profile):
        """Ранжирует проекты по интересам и навыкам волонтёра."""
        skills = self._split_profile_values(profile.skills if profile else None)
        interests = self._split_profile_values(
            profile.interests if profile else None
        )
        applied_project_ids = {
            application.shift.project_id
            for application in applications
            if application.status != 'cancelled'
        }
        interest_categories = {
            'социальная помощь': ['социальное'],
            'помощь детям': ['дети'],
            'помощь пожилым людям': ['социальное'],
            'образование': ['дети', 'образование'],
        }

        ranked_projects = []
        for project in projects:
            if project.id in applied_project_ids:
                continue

            category = (project.category or '').lower()
            project_text = ' '.join(
                (project.title or '', project.description or '', project.category or '')
            ).lower()
            score = 0

            for interest in interests:
                matching_categories = interest_categories.get(interest, [interest])
                if any(item in category for item in matching_categories):
                    score += 2
                elif interest in project_text:
                    score += 1

            score += sum(skill in project_text for skill in skills)
            if score:
                ranked_projects.append((score, project))

        ranked_projects.sort(
            key=lambda item: (item[0], item[1].created_at),
            reverse=True,
        )
        return [project for _, project in ranked_projects[:6]]

    @staticmethod
    def _split_profile_values(value):
        if not value:
            return []
        return [item.strip().lower() for item in value.split(';') if item.strip()]
