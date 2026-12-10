import datetime as dt
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.booking import Booking, RecurringSeries
from app.models.enums import (
    BookedBy,
    BookingStatus,
    GroupOccurrenceStatus,
    NotificationEvent,
    SystemNotificationEvent,
    UserRole,
)
from app.models.group import Group, GroupOccurrence
from app.models.lesson_type import LessonType
from app.models.subject import TutorSubject, TutorSubjectDirection
from app.models.tutor import TutorProfile
from app.models.user import User
from app.schemas.booking import BookingTutorUpdate, ManualBookingCreate
from app.services import (
    notification_service,
    schedule_service,
    student_service,
    system_notification_service,
    tutor_service,
)
from app.services.schedule_service import MSK
from app.utils.time import ensure_aware, utcnow

RECURRING_WEEKS_AHEAD = 8

# Для текста уведомлений: в письме "вторник, 18:30" читается, а weekday=1 - нет.
WEEKDAY_NAMES_MSK = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)


def _fmt_date_time(moment: dt.datetime) -> tuple[str, str]:
    """Splits a moment into (date, time) strings in MSK for system-notification
    template placeholders {date}/{time}/{old_date}/{old_time}/{new_date}/{new_time} -
    see system_notification_service.DEFAULT_TEMPLATES."""
    local = ensure_aware(moment).astimezone(MSK)
    return f"{local:%d.%m.%Y}", f"{local:%H:%M}"


async def _get_active_lesson_type(db: AsyncSession, tutor_id: uuid.UUID, lesson_type_id: uuid.UUID) -> LessonType:
    result = await db.execute(
        select(LessonType).where(
            LessonType.id == lesson_type_id, LessonType.tutor_id == tutor_id, LessonType.is_active.is_(True)
        )
    )
    lesson_type = result.scalar_one_or_none()
    if lesson_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Тип занятия не найден")
    if lesson_type.format != "individual":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Тип занятия не является индивидуальным")
    return lesson_type


async def get_booking_or_404(db: AsyncSession, booking_id: uuid.UUID) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Занятие не найдено")
    return booking


async def list_bookings_for_student(db: AsyncSession, student_id: uuid.UUID) -> list[Booking]:
    result = await db.execute(
        select(Booking).where(Booking.student_id == student_id).order_by(Booking.start_at)
    )
    return list(result.scalars().all())


async def list_bookings_for_tutor(db: AsyncSession, tutor_id: uuid.UUID) -> list[Booking]:
    result = await db.execute(
        select(Booking).where(Booking.tutor_id == tutor_id).order_by(Booking.start_at)
    )
    return list(result.scalars().all())


async def has_had_booking(db: AsyncSession, tutor_id: uuid.UUID, student_id: uuid.UUID) -> bool:
    """One half of the access check for GET /tutors/me/students/{id} (see
    app/services/group_service.has_group_membership_with_tutor for the other half) -
    a tutor may view a student's detail page if they've ever had a booking together,
    regardless of current group membership."""
    result = await db.execute(
        select(Booking.id).where(Booking.tutor_id == tutor_id, Booking.student_id == student_id).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def get_student_names(db: AsyncSession, student_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    ids = {sid for sid in student_ids if sid is not None}
    if not ids:
        return {}
    result = await db.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
    return dict(result.all())


async def list_students_for_tutor(db: AsyncSession, tutor_id: uuid.UUID) -> list[dict]:
    """Ученики репетитора для выпадающих списков (запись вручную, выдача домашки):
    все, с кем есть или были занятия, плюс заведённые им вручную - последних надо
    выбирать ещё до первой записи, иначе их незачем было бы заводить.

    Сначала те, с кем занимались недавно; ученики без единого занятия - в конце.
    """
    last_lesson = (
        select(Booking.student_id, func.max(Booking.start_at).label("last_start_at"))
        .where(Booking.tutor_id == tutor_id, Booking.student_id.is_not(None))
        .group_by(Booking.student_id)
        .subquery()
    )
    result = await db.execute(
        select(User.id, User.first_name, User.last_name, User.grade, last_lesson.c.last_start_at)
        .outerjoin(last_lesson, last_lesson.c.student_id == User.id)
        .where(
            or_(
                last_lesson.c.last_start_at.is_not(None),
                User.managed_by_tutor_id == tutor_id,
            )
        )
        .order_by(last_lesson.c.last_start_at.desc().nulls_last())
    )
    return [
        {
            "id": student_id,
            "first_name": first_name,
            "last_name": last_name,
            "grade": grade,
            "last_lesson_at": last_start_at,
        }
        for student_id, first_name, last_name, grade, last_start_at in result.all()
    ]


async def get_series_active_map(db: AsyncSession, series_ids: list[uuid.UUID | None]) -> dict[uuid.UUID, bool]:
    ids = {sid for sid in series_ids if sid is not None}
    if not ids:
        return {}
    result = await db.execute(select(RecurringSeries.id, RecurringSeries.is_active).where(RecurringSeries.id.in_(ids)))
    return dict(result.all())


async def get_lesson_type_names(db: AsyncSession, lesson_type_ids: list[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = {i for i in lesson_type_ids if i is not None}
    if not ids:
        return {}
    result = await db.execute(select(LessonType.id, LessonType.name).where(LessonType.id.in_(ids)))
    return dict(result.all())


async def get_lesson_type_formats(db: AsyncSession, lesson_type_ids: list[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """"individual" / "group" per lesson type - lets every booking card show what kind
    of lesson it is (see BookingOut.lesson_type_format)."""
    ids = {i for i in lesson_type_ids if i is not None}
    if not ids:
        return {}
    result = await db.execute(select(LessonType.id, LessonType.format).where(LessonType.id.in_(ids)))
    return dict(result.all())


async def get_tutor_name_patronymic_map(db: AsyncSession, tutor_ids: list[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """"Имя Отчество" only (no surname) - the format used on student-facing booking
    cards, see api/v1/bookings.py::_to_booking_out."""
    ids = {i for i in tutor_ids if i is not None}
    if not ids:
        return {}
    result = await db.execute(
        select(TutorProfile.id, User.first_name, User.patronymic)
        .join(User, User.id == TutorProfile.user_id)
        .where(TutorProfile.id.in_(ids))
    )
    return {
        tutor_id: f"{first_name} {patronymic}" if patronymic else first_name
        for tutor_id, first_name, patronymic in result.all()
    }


async def list_all_bookings(
    db: AsyncSession,
    tutor_id: uuid.UUID | None = None,
    student_id: uuid.UUID | None = None,
    date_from: dt.datetime | None = None,
    date_to: dt.datetime | None = None,
    subject_id: uuid.UUID | None = None,
    direction_id: uuid.UUID | None = None,
    grade: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[Booking], int]:
    """Admin bookings list (see api/v1/admin.py). subject_id/direction_id/grade filter
    by attributes of the tutor/student rather than the booking itself - a booking
    doesn't record which subject was taught, so this narrows to "tutor teaches this
    subject/direction" and "student is in this grade" respectively, mirroring the
    subquery-based filtering tutor_service.search_catalog already uses for the public
    catalog's subject filter."""
    query = select(Booking)
    if tutor_id is not None:
        query = query.where(Booking.tutor_id == tutor_id)
    if student_id is not None:
        query = query.where(Booking.student_id == student_id)
    if date_from is not None:
        query = query.where(Booking.start_at >= date_from)
    if date_to is not None:
        query = query.where(Booking.start_at < date_to)
    if subject_id is not None:
        query = query.where(
            Booking.tutor_id.in_(select(TutorSubject.tutor_id).where(TutorSubject.subject_id == subject_id))
        )
    if direction_id is not None:
        query = query.where(
            Booking.tutor_id.in_(
                select(TutorSubject.tutor_id)
                .join(TutorSubjectDirection, TutorSubjectDirection.tutor_subject_id == TutorSubject.id)
                .where(TutorSubjectDirection.direction_id == direction_id)
            )
        )
    if grade is not None:
        query = query.where(Booking.student_id.in_(select(User.id).where(User.grade == grade)))

    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    query = query.order_by(Booking.start_at).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    return list(result.scalars().all()), total


async def get_tutor_display_names(db: AsyncSession, tutor_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Full "Фамилия Имя Отчество" tutor names, keyed by TutorProfile.id - used by the
    admin bookings list (unlike get_tutor_name_patronymic_map's "Имя Отчество"-only
    student-facing format)."""
    ids = {i for i in tutor_ids if i is not None}
    if not ids:
        return {}
    result = await db.execute(
        select(TutorProfile.id, User.display_name).join(User, User.id == TutorProfile.user_id).where(TutorProfile.id.in_(ids))
    )
    return dict(result.all())


async def generate_recurring_occurrences(
    db: AsyncSession,
    series: RecurringSeries,
    initiated_by: str,
    anchor_date: dt.date,
    weeks_ahead: int = RECURRING_WEEKS_AHEAD,
    start_offset: int = 1,
    enforce_schedule: bool = True,
) -> list[Booking]:
    """Creates upcoming occurrences for an active series (section 2.4), weekly from
    `anchor_date` (the date of the booking the series was created from - NOT "today":
    anchoring to today would drift the whole series if the first booking was made
    further out than a week, and could even generate a date earlier than the one the
    student actually picked). Weeks where a booking already exists or the slot is no
    longer available are silently skipped - the series has a gap rather than the whole
    generation failing.

    Окно не держится само: продлевает его top_up_active_series ниже, запускаемая
    по расписанию, - она и передаёт сюда anchor_date последнего занятия серии."""
    if not series.is_active:
        return []

    tutor = await db.get(TutorProfile, series.tutor_id)
    lesson_type = await db.get(LessonType, series.lesson_type_id)
    if tutor is None or lesson_type is None:
        return []

    # Постоянная ссылка на занятие с этим учеником: спрашиваем один раз на всю
    # серию, чтобы каждая новая неделя открывалась там же, где предыдущие.
    pair_link = await student_service.get_meeting_link(db, series.tutor_id, series.student_id)

    created: list[Booking] = []
    # Занятия, которые уже были у этого ученика в это же время и теперь стали частью
    # серии: их не создаём заново, но сохранить изменение всё равно нужно.
    adopted: list[Booking] = []
    for i in range(start_offset, start_offset + weeks_ahead):
        candidate_date = anchor_date + dt.timedelta(weeks=i)
        candidate_start_msk = dt.datetime.combine(candidate_date, series.start_time, tzinfo=MSK)
        candidate_start_utc = candidate_start_msk.astimezone(dt.timezone.utc)
        candidate_end_utc = candidate_start_utc + dt.timedelta(minutes=lesson_type.duration_minutes)

        existing = await db.execute(
            select(Booking).where(
                Booking.recurring_series_id == series.id, Booking.start_at == candidate_start_utc
            )
        )
        if existing.scalar_one_or_none() is not None:
            continue

        # Ученик мог записаться на несколько занятий вперёд сам - тогда эти недели
        # заняты его же записями. Забираем их в серию вместо того, чтобы пропускать
        # неделю как занятую: занятие в этот час всё равно состоится.
        same_lesson = await find_same_lesson(db, series.tutor_id, series.student_id, candidate_start_utc)
        if same_lesson is not None:
            same_lesson.recurring_series_id = series.id
            adopted.append(same_lesson)
            continue

        # Серию, назначенную репетитором, недельная сетка не ограничивает: он ставит
        # занятие там, где считает нужным, ровно как в ручной записи. Иначе
        # "каждый вторник в 18:00" вне его расписания молча породило бы одно занятие
        # вместо серии. Подтверждённая репетитором серия допускает накладки.
        if series.allow_overlap:
            if await _in_active_series(db, series.tutor_id, series.student_id, candidate_start_utc):
                continue
        elif enforce_schedule:
            if not await schedule_service.is_slot_available(db, tutor, lesson_type, candidate_start_utc):
                continue
        elif await schedule_service.has_conflict(db, tutor, lesson_type, candidate_start_utc):
            continue

        booking = Booking(
            tutor_id=series.tutor_id,
            student_id=series.student_id,
            lesson_type_id=series.lesson_type_id,
            start_at=candidate_start_utc,
            end_at=candidate_end_utc,
            status=BookingStatus.SCHEDULED.value,
            booked_by=initiated_by,
            recurring_series_id=series.id,
            meeting_link=pair_link,
        )
        db.add(booking)
        created.append(booking)

    if created or adopted:
        await db.commit()
        for booking in created:
            await db.refresh(booking)
    return created


async def top_up_active_series(db: AsyncSession) -> dict[str, int]:
    """Продлевает каждую активную серию так, чтобы впереди снова было
    RECURRING_WEEKS_AHEAD недель.

    Зачем: занятия серии создаются один раз, в момент включения еженедельности, и
    горизонт с каждой прошедшей неделей сокращался - через два месяца у ученика
    впереди не оставалось ни одного занятия, хотя серия активна. Эта функция
    запускается по расписанию (app.scripts.extend_schedules) и достраивает окно от
    последнего существующего занятия серии, а не от даты её создания: иначе
    пропущенные и перенесённые недели пересоздавались бы заново.

    Прошедшие недели не создаются никогда: если серия простаивала (репетитор
    вернулся к ней через месяц), отсчёт начинается с ближайшей будущей недели.
    """
    result = await db.execute(select(RecurringSeries).where(RecurringSeries.is_active.is_(True)))
    series_list = list(result.scalars().all())

    today_msk = utcnow().astimezone(MSK).date()
    horizon = today_msk + dt.timedelta(weeks=RECURRING_WEEKS_AHEAD)
    stats = {"series": len(series_list), "created": 0, "stalled": 0}

    for series in series_list:
        bookings = await db.execute(
            select(Booking.start_at, Booking.booked_by)
            .where(Booking.recurring_series_id == series.id)
            .order_by(Booking.start_at)
        )
        rows = bookings.all()
        if not rows:
            # Серия без единого занятия - продлевать нечего, точки отсчёта нет.
            continue

        # Кем серия заведена, тем и продлевается: занятие репетитора не обязано
        # попадать в его публичную сетку, а самостоятельная запись ученика - обязана.
        initiated_by = rows[0].booked_by or BookedBy.TUTOR.value
        anchor_date = ensure_aware(rows[-1].start_at).astimezone(MSK).date()

        # Первая неделя, которая ещё не наступила: (today - anchor) может быть и
        # отрицательной (занятия уже созданы вперёд), тогда смещение остаётся 1.
        weeks_behind = (today_msk - anchor_date).days // 7
        start_offset = max(1, weeks_behind + 1)
        first_candidate = anchor_date + dt.timedelta(weeks=start_offset)
        if first_candidate > horizon:
            # Окно и так полное - если серия раньше стояла, она уже расстоялась.
            if series.stall_notified_at is not None:
                series.stall_notified_at = None
                await db.commit()
            continue
        weeks_ahead = (horizon - first_candidate).days // 7 + 1

        created = await generate_recurring_occurrences(
            db,
            series,
            initiated_by=initiated_by,
            anchor_date=anchor_date,
            weeks_ahead=weeks_ahead,
            start_offset=start_offset,
            enforce_schedule=initiated_by == BookedBy.STUDENT.value,
        )
        stats["created"] += len(created)

        # Сдвинулся ли горизонт - вопрос не только к созданным занятиям: неделю могла
        # закрыть и запись ученика, которую серия забрала себе (см. adopted внутри
        # generate_recurring_occurrences).
        new_last = await db.scalar(
            select(func.max(Booking.start_at)).where(Booking.recurring_series_id == series.id)
        )
        advanced = new_last is not None and ensure_aware(new_last).astimezone(MSK).date() > anchor_date

        if advanced:
            # Серия ожила - о следующей остановке нужно предупредить заново.
            series.stall_notified_at = None
        elif series.stall_notified_at is None:
            await _warn_series_stalled(db, series)
            series.stall_notified_at = utcnow()
            stats["stalled"] += 1
        await db.commit()

    return stats


async def _warn_series_stalled(db: AsyncSession, series: RecurringSeries) -> None:
    """Сообщает репетитору, что еженедельные занятия перестали продлеваться.

    Без этого серия умирала тихо: время заняли другой записью, новые недели каждый
    раз пропускались, и узнать об этом можно было, только заметив пустоту в
    расписании через месяц.
    """
    tutor = await db.get(TutorProfile, series.tutor_id)
    student = await db.get(User, series.student_id)
    if tutor is None or student is None:
        return

    weekday = WEEKDAY_NAMES_MSK[series.weekday]
    time_str = series.start_time.strftime("%H:%M")
    body = (
        f"Не удалось продлить еженедельные занятия с {student.display_name} "
        f"({weekday}, {time_str}): это время уже занято другими записями. Перенесите "
        f"занятия на свободное время или остановите повтор во вкладке «Занятия»."
    )
    await notification_service.notify_tutor(
        db, series.tutor_id, NotificationEvent.RECURRING_SERIES_STALLED,
        "Еженедельные занятия не продлеваются", body,
    )
    await system_notification_service.notify(
        db, tutor.user_id, SystemNotificationEvent.RECURRING_SERIES_STALLED,
        student_name=student.display_name, weekday=weekday, time=time_str,
        bookings_url=f"{settings.frontend_base_url.rstrip('/')}/cabinet?tab=bookings",
    )


async def create_student_booking(
    db: AsyncSession, student: User, tutor_id: uuid.UUID, lesson_type_id: uuid.UUID, start_at: dt.datetime, repeat_weekly: bool
) -> Booking:
    tutor = await db.get(TutorProfile, tutor_id)
    if tutor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Репетитор не найден")
    lesson_type = await _get_active_lesson_type(db, tutor_id, lesson_type_id)

    if not await schedule_service.is_slot_available(db, tutor, lesson_type, start_at):
        raise HTTPException(status.HTTP_409_CONFLICT, "Выбранное время уже недоступно")

    # Проверяем ДО вставки: сразу после неё "первая запись" перестала бы быть первой.
    is_first_with_tutor = not await has_had_booking(db, tutor_id, student.id)

    end_at = start_at + dt.timedelta(minutes=lesson_type.duration_minutes)
    booking = Booking(
        tutor_id=tutor_id,
        student_id=student.id,
        lesson_type_id=lesson_type_id,
        start_at=start_at,
        end_at=end_at,
        status=BookingStatus.SCHEDULED.value,
        booked_by=BookedBy.STUDENT.value,
        # Репетитор мог однажды сделать ссылку постоянной - тогда она же и здесь,
        # иначе ученик записался бы на занятие без ссылки.
        meeting_link=await student_service.get_meeting_link(db, tutor_id, student.id),
    )
    db.add(booking)
    await db.commit()
    await db.refresh(booking)

    tutor_user = await db.get(User, tutor.user_id)
    if is_first_with_tutor and tutor_user is not None:
        # Первое занятие пары - развёрнутое письмо обоим (см. notify_first_booking).
        await notification_service.notify_first_booking(
            db,
            student=student,
            tutor_user=tutor_user,
            start_at=start_at,
            lesson_name=lesson_type.name,
        )
    else:
        await notification_service.notify_tutor(
            db,
            tutor_id,
            NotificationEvent.NEW_BOOKING,
            "Новая запись на занятие",
            f"{student.display_name} записался(-ась) на {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
        )

    if repeat_weekly:
        start_msk = start_at.astimezone(MSK)
        series = RecurringSeries(
            tutor_id=tutor_id,
            student_id=student.id,
            lesson_type_id=lesson_type_id,
            weekday=start_msk.weekday(),
            start_time=start_msk.time(),
        )
        db.add(series)
        await db.commit()
        await db.refresh(series)

        booking.recurring_series_id = series.id
        await db.commit()
        await db.refresh(booking)

        await generate_recurring_occurrences(
            db, series, initiated_by=BookedBy.STUDENT.value, anchor_date=start_msk.date()
        )
        # Читает api/v1/bookings.py, чтобы ученик увидел предупреждение сразу в ответе.
        booking.recurring_created = await _after_series_created(
            db, series, booking, requested_by_student=True
        )

    return booking


async def _after_series_created(
    db: AsyncSession, series: RecurringSeries, first: Booking, requested_by_student: bool = False
) -> int:
    """Сколько недель, кроме первой, оказалось в серии (созданных или забранных из
    уже существующих записей ученика).

    Если ни одной - серии не было: занятие одно, и еженедельным оно не считается.
    Раньше серия в таком случае оставалась жить с единственным занятием, и сайт
    показывал его «еженедельным» и в расписании, и во вкладке «Ученики», хотя ученику
    тут же сообщалось, что повтор не получился. А репетитор потом не мог включить
    повтор сам: это занятие уже числилось за серией, и попытка упиралась в
    «пересекается с этим же учеником».
    """
    others = await db.scalar(
        select(func.count())
        .select_from(Booking)
        .where(Booking.recurring_series_id == series.id, Booking.id != first.id)
    )
    if others:
        return int(others)

    first.recurring_series_id = None
    series.is_active = False
    series.stopped_at = utcnow()
    await db.commit()
    await db.refresh(first)
    # Репетитор назначал серию сам и видит отказ сразу в ответе. Ученику мы тоже
    # говорим сразу, но договариваться о постоянном времени ему - с репетитором, так
    # что тот должен узнать о просьбе.
    if requested_by_student:
        await _warn_series_not_started(db, series, first)
    return 0


async def _warn_series_not_started(db: AsyncSession, series: RecurringSeries, first: Booking) -> None:
    tutor = await db.get(TutorProfile, series.tutor_id)
    student = await db.get(User, series.student_id)
    if tutor is None or student is None:
        return

    weekday = WEEKDAY_NAMES_MSK[series.weekday]
    time_str = series.start_time.strftime("%H:%M")
    date_str = f"{ensure_aware(first.start_at).astimezone(MSK):%d.%m.%Y}"
    body = (
        f"{student.display_name} хотел(а) заниматься еженедельно ({weekday}, {time_str}), "
        f"но на следующих неделях это время занято. Записано только занятие {date_str} - "
        f"подберите с учеником постоянное время."
    )
    await notification_service.notify_tutor(
        db, series.tutor_id, NotificationEvent.RECURRING_SERIES_STALLED,
        "Еженедельные занятия не получились", body,
    )
    await system_notification_service.notify(
        db, tutor.user_id, SystemNotificationEvent.RECURRING_SERIES_NOT_STARTED,
        student_name=student.display_name, weekday=weekday, time=time_str, date=date_str,
        students_url=f"{settings.frontend_base_url.rstrip('/')}/cabinet?tab=students",
    )


async def describe_conflicts(
    db: AsyncSession, tutor: TutorProfile, start_at: dt.datetime, end_at: dt.datetime
) -> list[str]:
    """Человеческое описание того, с чем пересекается предполагаемое время.

    Нужно, чтобы отказ был не «время занято», а «занято вот этим»: репетитор решает,
    ставить ли занятие внахлёст, и для этого должен видеть, поверх чего оно ляжет.
    Окно расширено на перерыв между занятиями - в него упирается та же проверка, что
    и в create_manual_booking, и «пересечение» может означать just нарушенный перерыв.
    """
    gap = dt.timedelta(minutes=tutor.break_between_lessons_minutes)
    window_start = start_at - gap
    window_end = end_at + gap

    bookings = await db.execute(
        select(Booking).where(
            Booking.tutor_id == tutor.id,
            Booking.status == BookingStatus.SCHEDULED.value,
            Booking.start_at < window_end,
            Booking.end_at > window_start,
        )
    )
    rows = list(bookings.scalars().all())
    student_names = await get_student_names(db, [b.student_id for b in rows if b.student_id])

    described: list[tuple[dt.datetime, str]] = []
    for booking in rows:
        who = student_names.get(booking.student_id, "занятие") if booking.student_id else "блок времени"
        described.append((ensure_aware(booking.start_at), _format_conflict(booking.start_at, booking.end_at, who)))

    occurrences = await db.execute(
        select(GroupOccurrence, Group.name)
        .join(Group, Group.id == GroupOccurrence.group_id)
        .where(
            Group.tutor_id == tutor.id,
            GroupOccurrence.status == GroupOccurrenceStatus.SCHEDULED.value,
            GroupOccurrence.start_at < window_end,
            GroupOccurrence.end_at > window_start,
        )
    )
    for occurrence, group_name in occurrences.all():
        described.append(
            (
                ensure_aware(occurrence.start_at),
                _format_conflict(occurrence.start_at, occurrence.end_at, f"группа «{group_name}»"),
            )
        )

    described.sort(key=lambda item: item[0])
    return [text for _, text in described]


def _format_conflict(start_at: dt.datetime, end_at: dt.datetime, who: str) -> str:
    start_msk = ensure_aware(start_at).astimezone(MSK)
    end_msk = ensure_aware(end_at).astimezone(MSK)
    return f"{start_msk:%d.%m %H:%M}-{end_msk:%H:%M} ({who})"


async def _start_series_from(
    db: AsyncSession, tutor: TutorProfile, booking: Booking, payload: ManualBookingCreate
) -> Booking:
    """Делает уже существующее занятие первым в еженедельной серии.

    Само занятие не трогаем: его создал ученик, и менять ему тип или длительность
    задним числом нельзя. Тип занятия для будущих недель берём из запроса репетитора,
    а если он его не указал - из этого же занятия.
    """
    lesson_type_id = payload.lesson_type_id or booking.lesson_type_id
    if lesson_type_id is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Для еженедельных занятий нужен тип занятия",
        )

    start_msk = ensure_aware(booking.start_at).astimezone(MSK)
    series = RecurringSeries(
        tutor_id=tutor.id,
        student_id=booking.student_id,
        lesson_type_id=lesson_type_id,
        weekday=start_msk.weekday(),
        start_time=start_msk.time(),
        allow_overlap=payload.allow_overlap is True,
    )
    db.add(series)
    await db.commit()
    await db.refresh(series)

    booking.recurring_series_id = series.id
    await db.commit()
    await db.refresh(booking)

    await generate_recurring_occurrences(
        db,
        series,
        initiated_by=BookedBy.TUTOR.value,
        anchor_date=start_msk.date(),
        enforce_schedule=False,
    )
    booking.recurring_created = await _after_series_created(db, series, booking)
    return booking


async def find_same_lesson(
    db: AsyncSession, tutor_id: uuid.UUID, student_id: uuid.UUID, start_at: dt.datetime
) -> Booking | None:
    """Уже назначенное занятие с тем же учеником в то же время, не входящее в
    действующую серию.

    Нужна, чтобы включение еженедельных занятий поверх записи, которую ученик сделал
    сам, не упиралось в «время занято» и не плодило дубль: это ровно то же занятие,
    его надо забрать в серию, а не создавать рядом второе. Занятия остановленной
    серии забираются так же - иначе повтор, однажды выключенный, нельзя было бы
    включить снова в то же время.
    """
    result = await db.execute(
        select(Booking)
        .outerjoin(RecurringSeries, RecurringSeries.id == Booking.recurring_series_id)
        .where(
            Booking.tutor_id == tutor_id,
            Booking.student_id == student_id,
            Booking.start_at == start_at,
            Booking.status == BookingStatus.SCHEDULED.value,
            or_(Booking.recurring_series_id.is_(None), RecurringSeries.is_active.is_(False)),
        )
    )
    return result.scalars().first()


async def _in_active_series(
    db: AsyncSession, tutor_id: uuid.UUID, student_id: uuid.UUID, start_at: dt.datetime
) -> bool:
    result = await db.execute(
        select(Booking.id)
        .join(RecurringSeries, RecurringSeries.id == Booking.recurring_series_id)
        .where(
            Booking.tutor_id == tutor_id,
            Booking.student_id == student_id,
            Booking.start_at == start_at,
            Booking.status == BookingStatus.SCHEDULED.value,
            RecurringSeries.is_active.is_(True),
        )
    )
    return result.first() is not None


async def create_manual_booking(db: AsyncSession, tutor: TutorProfile, payload: ManualBookingCreate) -> Booking:
    student = None
    is_first_with_tutor = False
    if payload.student_id is not None:
        student = await db.get(User, payload.student_id)
        if student is None or student.role != "student":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ученик не найден")
        # Как и в записи ученика: считаем до вставки самой записи.
        is_first_with_tutor = not await has_had_booking(db, tutor.id, student.id)

    lesson_type = None
    if payload.lesson_type_id is not None:
        result = await db.execute(
            select(LessonType).where(LessonType.id == payload.lesson_type_id, LessonType.tutor_id == tutor.id)
        )
        lesson_type = result.scalar_one_or_none()
        if lesson_type is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Тип занятия не найден")

    if payload.end_at <= payload.start_at:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Время окончания должно быть позже начала")

    # Частый случай: ученик записался сам, а потом попросил сделать занятие
    # еженедельным. Своя же запись выглядела бы как пересечение, и репетитору
    # пришлось бы сначала удалять её руками. Вместо этого забираем её в серию как
    # первое занятие - время и ученик те же, создавать рядом второе занятие незачем.
    existing = None
    if payload.student_id is not None and payload.repeat_weekly:
        existing = await find_same_lesson(db, tutor.id, payload.student_id, payload.start_at)
        if payload.allow_overlap is False:
            recurring_type = lesson_type
            if recurring_type is None and existing is not None and existing.lesson_type_id is not None:
                recurring_type = await db.get(LessonType, existing.lesson_type_id)
            conflicts = [] if existing else await describe_conflicts(db, tutor, payload.start_at, payload.end_at)
            if recurring_type is not None:
                for week in range(1, RECURRING_WEEKS_AHEAD + 1):
                    start = payload.start_at + dt.timedelta(weeks=week)
                    if await find_same_lesson(db, tutor.id, payload.student_id, start):
                        continue
                    if await _in_active_series(db, tutor.id, payload.student_id, start):
                        continue
                    end = start + dt.timedelta(minutes=recurring_type.duration_minutes)
                    conflicts.extend(await describe_conflicts(db, tutor, start, end))
            if conflicts:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {"code": "series_overlap", "conflicts": list(dict.fromkeys(conflicts))},
                )
    if existing is not None:
        return await _start_series_from(db, tutor, existing, payload)
    if (
        payload.student_id is not None
        and payload.repeat_weekly
        and await _in_active_series(db, tutor.id, payload.student_id, payload.start_at)
    ):
        # Иначе отказ звучал бы как «пересекается с <этим же учеником>», и было бы
        # непонятно, что не так.
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Это занятие уже еженедельное - у ученика есть повтор в это время"
        )

    reserved_zones = await schedule_service.get_reserved_zones(
        db,
        tutor.id,
        payload.start_at - dt.timedelta(days=1),
        payload.end_at + dt.timedelta(days=1),
        tutor.break_between_lessons_minutes,
    )
    if schedule_service.slot_conflicts(
        payload.start_at, payload.end_at, tutor.break_between_lessons_minutes, reserved_zones
    ) and not payload.allow_overlap:
        # Не запрет, а вопрос: интерфейс показывает, с чем пересекается, и повторяет
        # запрос с allow_overlap, если репетитор всё же настаивает. Сознательный
        # нахлёст - его право: он один знает, что в это время действительно возможно.
        conflicts = await describe_conflicts(db, tutor, payload.start_at, payload.end_at)
        listed = "; ".join(conflicts) if conflicts else "существующей записью"
        raise HTTPException(status.HTTP_409_CONFLICT, f"Время пересекается с: {listed}")

    booking = Booking(
        tutor_id=tutor.id,
        student_id=payload.student_id,
        lesson_type_id=payload.lesson_type_id,
        start_at=payload.start_at,
        end_at=payload.end_at,
        status=BookingStatus.SCHEDULED.value,
        is_manual_block=payload.student_id is None,
        booked_by=BookedBy.TUTOR.value,
        meeting_link=payload.meeting_link
        or await student_service.get_meeting_link(db, tutor.id, payload.student_id),
        notes=payload.notes,
    )
    db.add(booking)
    await db.commit()
    await db.refresh(booking)

    # Занятие, назначенное репетитором вручную, для ученика такая же новость, как
    # и своя запись - если это их первое занятие, письмо получают оба.
    if is_first_with_tutor and student is not None:
        tutor_user = await db.get(User, tutor.user_id)
        if tutor_user is not None:
            await notification_service.notify_first_booking(
                db,
                student=student,
                tutor_user=tutor_user,
                start_at=payload.start_at,
                lesson_name=lesson_type.name if lesson_type else None,
            )

    if payload.repeat_weekly and payload.student_id is not None and lesson_type is not None:
        start_msk = payload.start_at.astimezone(MSK)
        series = RecurringSeries(
            tutor_id=tutor.id,
            student_id=payload.student_id,
            lesson_type_id=lesson_type.id,
            weekday=start_msk.weekday(),
            start_time=start_msk.time(),
            allow_overlap=payload.allow_overlap is True,
        )
        db.add(series)
        await db.commit()
        await db.refresh(series)

        booking.recurring_series_id = series.id
        await db.commit()
        await db.refresh(booking)

        await generate_recurring_occurrences(
            db,
            series,
            initiated_by=BookedBy.TUTOR.value,
            anchor_date=start_msk.date(),
            enforce_schedule=False,
        )
        booking.recurring_created = await _after_series_created(db, series, booking)

    return booking


async def update_booking_by_tutor(db: AsyncSession, booking: Booking, payload: BookingTutorUpdate) -> Booking:
    data = payload.model_dump(exclude_unset=True, exclude={"apply_link_to_student"})
    for field, value in data.items():
        setattr(booking, field, value)
    if booking.student_id is not None:
        booking.is_manual_block = False
    await db.commit()
    await db.refresh(booking)

    if payload.apply_link_to_student and booking.student_id is not None and "meeting_link" in data:
        await apply_meeting_link_to_student(
            db, booking.tutor_id, booking.student_id, booking.meeting_link
        )

    return booking


async def apply_meeting_link_to_student(
    db: AsyncSession, tutor_id: uuid.UUID, student_id: uuid.UUID, link: str | None
) -> None:
    """Постоянная ссылка на занятие с учеником: запоминаем у пары и раскладываем по
    всем его запланированным занятиям.

    Запоминать обязательно: новая еженедельная серия, следующие недели и записи,
    которые ученик сделает сам, создаются позже и берут ссылку уже отсюда (см.
    create_student_booking и generate_recurring_occurrences). Раскладывать по
    существующим - тоже: иначе смена ссылки не дошла бы до уже назначенных занятий.
    """
    await student_service.set_meeting_link(db, tutor_id, student_id, link)

    result = await db.execute(
        select(Booking).where(
            Booking.tutor_id == tutor_id,
            Booking.student_id == student_id,
            Booking.status == BookingStatus.SCHEDULED.value,
        )
    )
    for booking in result.scalars().all():
        booking.meeting_link = link
    await db.commit()


async def delete_booking(db: AsyncSession, booking: Booking) -> None:
    await db.delete(booking)
    await db.commit()


async def set_booking_outcome(db: AsyncSession, tutor: TutorProfile, booking: Booking, outcome: str) -> Booking:
    """Tutor-recorded result of a past individual lesson (activity log). Only valid
    for a booking that actually took place as scheduled - a cancelled/rescheduled
    booking never "happens", so it has no outcome to record."""
    if booking.tutor_id != tutor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Это не ваше занятие")
    if booking.status != BookingStatus.SCHEDULED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "У отменённого или перенесённого занятия нет результата")
    if ensure_aware(booking.end_at) > utcnow():
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие ещё не состоялось")

    booking.outcome = outcome
    await db.commit()
    await db.refresh(booking)
    return booking


async def _count_since(db: AsyncSession, tutor_id: uuid.UUID, student_id: uuid.UUID, status_value: str, since: dt.datetime) -> int:
    result = await db.execute(
        select(Booking).where(
            Booking.tutor_id == tutor_id,
            Booking.student_id == student_id,
            Booking.status == status_value,
            Booking.cancelled_at.is_not(None),
            Booking.cancelled_at >= since,
        )
    )
    return len(result.scalars().all())


def _start_of_month(now: dt.datetime) -> dt.datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def _check_booking_actor(db: AsyncSession, booking: Booking, actor: User) -> bool:
    """Ownership check shared by cancel/reschedule - `actor` may be either the
    student on the booking or the tutor who owns it. Returns whether the actor is
    the tutor, which callers use to decide whether the cancellation/reschedule
    policy (hours-before/per-month limits) applies - that policy only exists to
    bound student-initiated changes; a tutor managing their own schedule isn't
    subject to it - and who to notify afterwards."""
    if actor.role == UserRole.TUTOR.value:
        profile = await tutor_service.get_profile_by_user_id(db, actor.id)
        if booking.tutor_id != profile.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Это не ваше занятие")
        return True
    if booking.student_id != actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Это не ваше занятие")
    return False


async def cancel_booking(db: AsyncSession, booking: Booking, actor: User, reason: str | None) -> Booking:
    is_tutor = await _check_booking_actor(db, booking, actor)
    if booking.status != BookingStatus.SCHEDULED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие уже отменено, перенесено или завершено")

    now = utcnow()
    start_at = ensure_aware(booking.start_at)

    if not is_tutor:
        tutor = await db.get(TutorProfile, booking.tutor_id)
        if start_at - now < dt.timedelta(hours=tutor.cancel_min_hours_before):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Отменить можно не позднее чем за {tutor.cancel_min_hours_before} ч. до занятия",
            )

        cancels_this_month = await _count_since(
            db, booking.tutor_id, actor.id, BookingStatus.CANCELLED_BY_STUDENT.value, _start_of_month(now)
        )
        if cancels_this_month >= tutor.cancel_max_per_month:
            raise HTTPException(status.HTTP_409_CONFLICT, "Превышен лимит отмен занятий в этом месяце")

    booking.status = BookingStatus.CANCELLED_BY_TUTOR.value if is_tutor else BookingStatus.CANCELLED_BY_STUDENT.value
    booking.cancelled_by = BookedBy.TUTOR.value if is_tutor else BookedBy.STUDENT.value
    booking.cancelled_at = now
    booking.cancel_reason = reason
    await db.commit()
    await db.refresh(booking)

    date_str, time_str = _fmt_date_time(start_at)
    if is_tutor:
        if booking.student_id is not None:
            await notification_service.notify(
                db,
                booking.student_id,
                NotificationEvent.SCHEDULE_CHANGE,
                "Репетитор отменил занятие",
                f"Занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК) отменено репетитором.",
            )
            await system_notification_service.notify(
                db, booking.student_id, SystemNotificationEvent.BOOKING_CANCELLED_BY_TUTOR,
                date=date_str, time=time_str,
            )
    else:
        await notification_service.notify_tutor(
            db,
            booking.tutor_id,
            NotificationEvent.SCHEDULE_CHANGE,
            "Ученик отменил занятие",
            f"{actor.display_name} отменил(а) занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
        )
        await system_notification_service.notify(
            db, tutor.user_id, SystemNotificationEvent.BOOKING_CANCELLED_BY_STUDENT,
            student_name=actor.display_name, date=date_str, time=time_str,
        )
    return booking


async def get_reschedule_context(db: AsyncSession, booking: Booking, actor: User) -> tuple[TutorProfile, LessonType]:
    """Ownership/eligibility checks shared by the reschedule-availability browsing
    endpoints and the actual reschedule action - see api/v1/bookings.py. `actor` may
    be either the student on the booking or the tutor who owns it."""
    await _check_booking_actor(db, booking, actor)
    if booking.status != BookingStatus.SCHEDULED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие уже отменено, перенесено или завершено")
    if booking.lesson_type_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие без типа нельзя перенести")

    tutor = await db.get(TutorProfile, booking.tutor_id)
    lesson_type = await db.get(LessonType, booking.lesson_type_id)
    if tutor is None or lesson_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Репетитор или тип занятия не найден")
    return tutor, lesson_type


async def reschedule_booking(
    db: AsyncSession,
    booking: Booking,
    actor: User,
    new_start_at: dt.datetime,
    lesson_type_id: uuid.UUID | None = None,
    duration_minutes: int | None = None,
) -> Booking:
    tutor, lesson_type = await get_reschedule_context(db, booking, actor)
    is_tutor = actor.role == UserRole.TUTOR.value
    now = utcnow()
    start_at = ensure_aware(booking.start_at)

    if not is_tutor and (lesson_type_id is not None or duration_minutes is not None):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Менять тип и длительность занятия может только репетитор"
        )

    if lesson_type_id is not None and lesson_type_id != booking.lesson_type_id:
        new_type = await db.get(LessonType, lesson_type_id)
        if new_type is None or new_type.tutor_id != booking.tutor_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Тип занятия не найден")
        lesson_type = new_type

    if not is_tutor:
        if start_at - now < dt.timedelta(hours=tutor.reschedule_min_hours_before):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Перенести можно не позднее чем за {tutor.reschedule_min_hours_before} ч. до занятия",
            )

        reschedules_this_month = await _count_since(
            db, booking.tutor_id, actor.id, BookingStatus.RESCHEDULED.value, _start_of_month(now)
        )
        if reschedules_this_month >= tutor.reschedule_max_per_month:
            raise HTTPException(status.HTTP_409_CONFLICT, "Превышен лимит переносов занятий в этом месяце")

    # Проверка доступности слота - это свод правил для ученика: рабочие часы, запас по
    # времени, отсутствие пересечений, не в прошлом. К репетитору она не применяется
    # вовсе: у него бывает необходимость перенести занятие и на вчера (записать уже
    # проведённое), и внакладку с другим - это его календарь и его ответственность.
    if not is_tutor and not await schedule_service.is_slot_available(
        db, tutor, lesson_type, new_start_at, exclude_booking_id=booking.id
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Выбранное время уже недоступно")

    new_duration = duration_minutes or lesson_type.duration_minutes
    new_end_at = new_start_at + dt.timedelta(minutes=new_duration)
    new_booking = Booking(
        tutor_id=booking.tutor_id,
        student_id=booking.student_id,
        lesson_type_id=lesson_type.id,
        start_at=new_start_at,
        end_at=new_end_at,
        status=BookingStatus.SCHEDULED.value,
        booked_by=BookedBy.TUTOR.value if is_tutor else BookedBy.STUDENT.value,
        meeting_link=booking.meeting_link,
        recurring_series_id=booking.recurring_series_id,
        rescheduled_from_id=booking.id,
    )
    db.add(new_booking)

    booking.status = BookingStatus.RESCHEDULED.value
    booking.cancelled_by = BookedBy.TUTOR.value if is_tutor else BookedBy.STUDENT.value
    booking.cancelled_at = now

    await db.commit()
    await db.refresh(new_booking)

    old_date_str, old_time_str = _fmt_date_time(start_at)
    new_date_str, new_time_str = _fmt_date_time(new_start_at)
    if is_tutor:
        if booking.student_id is not None:
            await notification_service.notify(
                db,
                booking.student_id,
                NotificationEvent.SCHEDULE_CHANGE,
                "Репетитор перенёс занятие",
                f"Занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК) перенесено репетитором "
                f"на {new_start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
            )
            await system_notification_service.notify(
                db, booking.student_id, SystemNotificationEvent.BOOKING_RESCHEDULED_BY_TUTOR,
                old_date=old_date_str, old_time=old_time_str, new_date=new_date_str, new_time=new_time_str,
            )
    else:
        await notification_service.notify_tutor(
            db,
            booking.tutor_id,
            NotificationEvent.SCHEDULE_CHANGE,
            "Ученик перенёс занятие",
            f"{actor.display_name} перенёс(ла) занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} "
            f"на {new_start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
        )
        if tutor.user_id is not None:
            await system_notification_service.notify(
                db, tutor.user_id, SystemNotificationEvent.BOOKING_RESCHEDULED_BY_STUDENT,
                student_name=actor.display_name,
                old_date=old_date_str, old_time=old_time_str, new_date=new_date_str, new_time=new_time_str,
            )
    return new_booking


async def get_admin_reschedule_context(db: AsyncSession, booking: Booking) -> tuple[TutorProfile, int]:
    """Like get_reschedule_context, but for the admin path: no ownership check, and
    works for bookings without a lesson_type (manual blocks) by deriving a default
    duration from the booking itself instead of requiring a LessonType row."""
    if booking.status != BookingStatus.SCHEDULED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие уже отменено, перенесено или завершено")
    tutor = await db.get(TutorProfile, booking.tutor_id)
    if tutor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Репетитор не найден")
    duration_minutes = int((ensure_aware(booking.end_at) - ensure_aware(booking.start_at)).total_seconds() // 60)
    return tutor, duration_minutes


async def admin_reschedule_booking(
    db: AsyncSession, booking: Booking, new_start_at: dt.datetime, duration_minutes: int | None = None
) -> Booking:
    """Admin override: moves any scheduled booking (typed or a manual block) to a
    new time, by default preserving its original duration (or a caller-supplied
    override). Unlike the tutor/student paths this has no policy limits and doesn't
    require a lesson_type - only a basic double-booking check, since admin has full
    override authority (AdminView's own "Полный доступ ко всей системе")."""
    if booking.status != BookingStatus.SCHEDULED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Занятие уже отменено, перенесено или завершено")

    tutor = await db.get(TutorProfile, booking.tutor_id)
    if tutor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Репетитор не найден")

    now = utcnow()
    start_at = ensure_aware(booking.start_at)
    duration = (
        dt.timedelta(minutes=duration_minutes) if duration_minutes else ensure_aware(booking.end_at) - start_at
    )
    new_end_at = new_start_at + duration

    reserved_zones = await schedule_service.get_reserved_zones(
        db,
        tutor.id,
        new_start_at - dt.timedelta(days=1),
        new_end_at + dt.timedelta(days=1),
        tutor.break_between_lessons_minutes,
        exclude_booking_id=booking.id,
    )
    if schedule_service.slot_conflicts(new_start_at, new_end_at, tutor.break_between_lessons_minutes, reserved_zones):
        raise HTTPException(status.HTTP_409_CONFLICT, "Выбранное время уже недоступно")

    new_booking = Booking(
        tutor_id=booking.tutor_id,
        student_id=booking.student_id,
        lesson_type_id=booking.lesson_type_id,
        start_at=new_start_at,
        end_at=new_end_at,
        status=BookingStatus.SCHEDULED.value,
        booked_by=BookedBy.ADMIN.value,
        is_manual_block=booking.is_manual_block,
        meeting_link=booking.meeting_link,
        notes=booking.notes,
        recurring_series_id=booking.recurring_series_id,
        rescheduled_from_id=booking.id,
    )
    db.add(new_booking)

    booking.status = BookingStatus.RESCHEDULED.value
    booking.cancelled_by = BookedBy.ADMIN.value
    booking.cancelled_at = now

    await db.commit()
    await db.refresh(new_booking)

    if booking.student_id is not None:
        await notification_service.notify(
            db,
            booking.student_id,
            NotificationEvent.SCHEDULE_CHANGE,
            "Занятие перенесено администрацией",
            f"Занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК) перенесено "
            f"на {new_start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
        )
        old_date_str, old_time_str = _fmt_date_time(start_at)
        new_date_str, new_time_str = _fmt_date_time(new_start_at)
        await system_notification_service.notify(
            db, booking.student_id, SystemNotificationEvent.BOOKING_RESCHEDULED_BY_TUTOR,
            old_date=old_date_str, old_time=old_time_str, new_date=new_date_str, new_time=new_time_str,
        )
    await notification_service.notify_tutor(
        db,
        booking.tutor_id,
        NotificationEvent.SCHEDULE_CHANGE,
        "Занятие перенесено администрацией",
        f"Занятие {start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК) перенесено "
        f"на {new_start_at.astimezone(MSK):%d.%m.%Y %H:%M} (МСК).",
    )
    return new_booking


async def stop_recurring_series(db: AsyncSession, series: RecurringSeries, actor: User) -> RecurringSeries:
    """Останавливает серию. Останавливать может и ученик, и репетитор, который её ведёт:
    ученик, заведённый вручную, сам этого сделать не может - в аккаунт никто не входит."""
    if actor.role == UserRole.TUTOR.value:
        profile = await tutor_service.get_profile_by_user_id(db, actor.id)
        if series.tutor_id != profile.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Это не ваша серия занятий")
    elif series.student_id != actor.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Это не ваша серия занятий")
    series.is_active = False
    series.stopped_at = utcnow()
    await db.commit()
    await db.refresh(series)
    return series


async def list_active_series_for_tutor(db: AsyncSession, tutor_id: uuid.UUID) -> list[dict]:
    """Действующие еженедельные серии репетитора с пропущенными из-за занятости неделями."""
    result = await db.execute(
        select(RecurringSeries, LessonType, User.display_name)
        .join(LessonType, LessonType.id == RecurringSeries.lesson_type_id)
        .join(User, User.id == RecurringSeries.student_id)
        .where(RecurringSeries.tutor_id == tutor_id, RecurringSeries.is_active.is_(True))
        .order_by(RecurringSeries.weekday, RecurringSeries.start_time)
    )
    rows = result.all()
    tutor = await db.get(TutorProfile, tutor_id) if rows else None
    return [
        {
            "id": series.id,
            "tutor_id": series.tutor_id,
            "student_id": series.student_id,
            "lesson_type_id": series.lesson_type_id,
            "weekday": series.weekday,
            "start_time": series.start_time,
            "is_active": series.is_active,
            "lesson_type_name": lesson_type.name,
            "student_display_name": student_display_name,
            "skipped_weeks": await _skipped_weeks(db, tutor, series, lesson_type) if tutor else [],
        }
        for series, lesson_type, student_display_name in rows
    ]


async def _skipped_weeks(
    db: AsyncSession, tutor: TutorProfile, series: RecurringSeries, lesson_type: LessonType
) -> list[dict]:
    """Будущие недели серии (до горизонта продления), где её занятия нет, а время
    занято чем-то другим.

    Серия такие недели пропускает молча (generate_recurring_occurrences), и без этого
    списка репетитор узнал бы о дыре, только наткнувшись на неё в расписании. Недели,
    где занятие серии было и его отменили или перенесли, - не пропуск: запись серии на
    это время есть, просто в другом статусе.
    """
    starts = await db.execute(select(Booking.start_at).where(Booking.recurring_series_id == series.id))
    taken = {ensure_aware(start) for start in starts.scalars().all()}
    if not taken:
        return []

    now = utcnow()
    first_msk = min(taken).astimezone(MSK).date()
    today_msk = now.astimezone(MSK).date()
    horizon = today_msk + dt.timedelta(weeks=RECURRING_WEEKS_AHEAD)
    day = max(today_msk, first_msk)
    day += dt.timedelta(days=(series.weekday - day.weekday()) % 7)

    skipped: list[dict] = []
    while day <= horizon:
        start_utc = dt.datetime.combine(day, series.start_time, tzinfo=MSK).astimezone(dt.timezone.utc)
        if start_utc > now and start_utc not in taken:
            end_utc = start_utc + dt.timedelta(minutes=lesson_type.duration_minutes)
            conflicts = await describe_conflicts(db, tutor, start_utc, end_utc)
            if conflicts:
                skipped.append({"date": day, "conflicts": conflicts})
        day += dt.timedelta(weeks=1)
    return skipped


async def list_active_series_for_student(db: AsyncSession, student_id: uuid.UUID) -> list[dict]:
    """Enriched for display (section 3.1's stop-recurring flow lives in student
    settings, not next to every generated booking row)."""
    result = await db.execute(
        select(RecurringSeries, LessonType.name, User.display_name)
        .join(LessonType, LessonType.id == RecurringSeries.lesson_type_id)
        .join(TutorProfile, TutorProfile.id == RecurringSeries.tutor_id)
        .join(User, User.id == TutorProfile.user_id)
        .where(RecurringSeries.student_id == student_id, RecurringSeries.is_active.is_(True))
        .order_by(RecurringSeries.weekday, RecurringSeries.start_time)
    )
    return [
        {
            "id": series.id,
            "tutor_id": series.tutor_id,
            "student_id": series.student_id,
            "lesson_type_id": series.lesson_type_id,
            "weekday": series.weekday,
            "start_time": series.start_time,
            "is_active": series.is_active,
            "lesson_type_name": lesson_type_name,
            "tutor_display_name": tutor_display_name,
        }
        for series, lesson_type_name, tutor_display_name in result.all()
    ]
