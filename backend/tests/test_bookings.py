import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking, RecurringSeries
from app.models.enums import SystemNotificationEvent
from app.models.system_notification import SystemNotification
from app.services import booking_service
from app.utils.time import ensure_aware, utcnow

MSK = ZoneInfo("Europe/Moscow")


async def _register(client: AsyncClient, email: str, role: str) -> dict:
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "supersecret1",
            "first_name": "Test",
            "last_name": role,
            "role": role,
            "pd_consent": True,
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    headers = {"Authorization": f"Bearer {body['tokens']['access_token']}"}
    return {"headers": headers, "user": body["user"]}


def _next_weekday_datetime(weekday: int, hour: int, weeks_ahead: int = 2) -> dt.datetime:
    today = dt.date.today()
    days_ahead = (weekday - today.weekday()) % 7
    target_date = today + dt.timedelta(days=days_ahead + 7 * weeks_ahead)
    return dt.datetime.combine(target_date, dt.time(hour, 0), tzinfo=MSK)


async def _setup_tutor(client: AsyncClient, email: str, min_lead_time_hours: int = 1, **profile_overrides) -> dict:
    tutor = await _register(client, email, "tutor")
    patch = {"min_lead_time_hours": min_lead_time_hours, **profile_overrides}
    await client.patch("/api/v1/tutors/me", headers=tutor["headers"], json=patch)
    lesson_type_resp = await client.post(
        "/api/v1/tutors/me/lesson-types",
        headers=tutor["headers"],
        json={"name": "Занятие", "format": "individual", "duration_minutes": 60, "price": 1000},
    )
    assert lesson_type_resp.status_code == 201, lesson_type_resp.text
    tutor["lesson_type_id"] = lesson_type_resp.json()["id"]
    tutor["id"] = (await client.get("/api/v1/tutors/me", headers=tutor["headers"])).json()["id"]
    await client.put(
        "/api/v1/tutors/me/availability",
        headers=tutor["headers"],
        json={"intervals": [{"weekday": 0, "start_time": "09:00:00", "end_time": "20:00:00"}]},
    )
    return tutor


async def test_student_books_and_lists_lesson(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor1@example.com")
    student = await _register(client, "book-student1@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": start_at.isoformat()},
    )
    assert resp.status_code == 201, resp.text
    booking = resp.json()
    assert booking["status"] == "scheduled"
    assert booking["booked_by"] == "student"
    # Student-facing responses carry the lesson type name and the tutor's "Имя
    # Отчество" (no surname) so booking cards don't need a separate lookup.
    assert booking["lesson_type_name"] == "Занятие"
    assert booking["lesson_type_format"] == "individual"
    assert booking["tutor_display_name"] == "Test"

    student_list_resp = await client.get("/api/v1/bookings/me", headers=student["headers"])
    student_list = student_list_resp.json()
    assert len(student_list) == 1
    assert student_list[0]["lesson_type_name"] == "Занятие"
    assert student_list[0]["lesson_type_format"] == "individual"
    assert student_list[0]["tutor_display_name"] == "Test"

    # Tutor-facing responses also carry the lesson type - previously only the
    # student's own view knew what kind of lesson a booking was for.
    tutor_list = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    assert len(tutor_list) == 1
    assert tutor_list[0]["lesson_type_name"] == "Занятие"
    assert tutor_list[0]["lesson_type_format"] == "individual"


async def test_lesson_note_is_the_tutors_alone(client: AsyncClient) -> None:
    """Примечание к занятию - блокнот репетитора, как и примечание к ученику: ученик
    не получает его ни в списке, ни в ответе на свою отмену. Тип занятия при этом видят
    оба."""
    tutor = await _setup_tutor(client, "book-tutor-notes@example.com")
    student = await _register(client, "book-student-notes@example.com", "student")

    start_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)
    end_at = start_at + dt.timedelta(hours=1)
    create_resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "end_at": end_at.isoformat(),
            "notes": "Повторить домашнее задание перед началом",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["notes"] == "Повторить домашнее задание перед началом"
    assert created["lesson_type_name"] == "Занятие"
    assert created["lesson_type_format"] == "individual"

    tutor_list = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    assert tutor_list[0]["notes"] == "Повторить домашнее задание перед началом"

    student_list = (await client.get("/api/v1/bookings/me", headers=student["headers"])).json()
    assert student_list[0]["notes"] is None
    assert student_list[0]["lesson_type_name"] == "Занятие"

    # Примечание правится и после создания - и снимается пустым значением.
    booking_id = created["id"]
    edited = await client.patch(
        f"/api/v1/bookings/{booking_id}", headers=tutor["headers"], json={"notes": "Начать с дробей"}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["notes"] == "Начать с дробей"

    # Ученик сам не может его записать: правка занятия - только у репетитора.
    forbidden = await client.patch(
        f"/api/v1/bookings/{booking_id}", headers=student["headers"], json={"notes": "моё"}
    )
    assert forbidden.status_code == 403

    cancelled = await client.post(f"/api/v1/bookings/{booking_id}/cancel", headers=student["headers"], json={})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["notes"] is None

    cleared = await client.patch(f"/api/v1/bookings/{booking_id}", headers=tutor["headers"], json={"notes": None})
    assert cleared.json()["notes"] is None


async def test_lesson_note_length_is_capped(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor-notes-cap@example.com")
    start_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)
    resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(hours=1)).isoformat(),
            "notes": "x" * 2001,
        },
    )
    assert resp.status_code == 422


async def test_booking_conflict_rejected(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor2@example.com")
    student = await _register(client, "book-student2@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    payload = {
        "tutor_id": tutor["id"],
        "lesson_type_id": tutor["lesson_type_id"],
        "start_at": start_at.isoformat(),
    }
    first = await client.post("/api/v1/bookings", headers=student["headers"], json=payload)
    assert first.status_code == 201

    second = await client.post("/api/v1/bookings", headers=student["headers"], json=payload)
    assert second.status_code == 409


async def test_cancel_respects_min_hours_before(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor3@example.com", cancel_min_hours_before=48)
    student = await _register(client, "book-student3@example.com", "student")

    # Manual tutor bookings skip the weekly-availability grid entirely, so this is a
    # deterministic way to get a booking "soon" (well inside the 48h cancel deadline)
    # regardless of what weekday/time the test happens to run at.
    start_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5)
    end_at = start_at + dt.timedelta(hours=1)
    create_resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "start_at": start_at.isoformat(),
            "end_at": end_at.isoformat(),
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    booking_id = create_resp.json()["id"]

    cancel_resp = await client.post(
        f"/api/v1/bookings/{booking_id}/cancel", headers=student["headers"], json={"reason": "test"}
    )
    assert cancel_resp.status_code == 409


async def test_cancel_monthly_limit(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor4@example.com", cancel_min_hours_before=1, cancel_max_per_month=1)
    student = await _register(client, "book-student4@example.com", "student")

    slot1 = _next_weekday_datetime(0, 10, weeks_ahead=2)
    slot2 = _next_weekday_datetime(0, 12, weeks_ahead=2)

    b1 = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": slot1.isoformat()},
    )
    b2 = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": slot2.isoformat()},
    )
    assert b1.status_code == 201 and b2.status_code == 201

    cancel1 = await client.post(f"/api/v1/bookings/{b1.json()['id']}/cancel", headers=student["headers"], json={})
    assert cancel1.status_code == 200

    cancel2 = await client.post(f"/api/v1/bookings/{b2.json()['id']}/cancel", headers=student["headers"], json={})
    assert cancel2.status_code == 409


async def test_reschedule_creates_new_booking_and_closes_old(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor5@example.com", reschedule_min_hours_before=1)
    student = await _register(client, "book-student5@example.com", "student")

    original_start = _next_weekday_datetime(0, 10)
    create_resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": original_start.isoformat()},
    )
    booking_id = create_resp.json()["id"]

    new_start = _next_weekday_datetime(0, 15)
    resched_resp = await client.post(
        f"/api/v1/bookings/{booking_id}/reschedule",
        headers=student["headers"],
        json={"new_start_at": new_start.isoformat()},
    )
    assert resched_resp.status_code == 200, resched_resp.text
    new_booking = resched_resp.json()
    assert new_booking["rescheduled_from_id"] == booking_id
    assert new_booking["status"] == "scheduled"

    student_list = (await client.get("/api/v1/bookings/me", headers=student["headers"])).json()
    by_id = {b["id"]: b for b in student_list}
    assert by_id[booking_id]["status"] == "rescheduled"
    assert by_id[new_booking["id"]]["status"] == "scheduled"


async def test_reschedule_availability_excludes_own_booking_and_rejects_other_students(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor5b@example.com", reschedule_min_hours_before=1)
    student = await _register(client, "book-student5b@example.com", "student")
    outsider = await _register(client, "book-student5c@example.com", "student")

    booked_start = _next_weekday_datetime(0, 10)
    create_resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": booked_start.isoformat()},
    )
    booking_id = create_resp.json()["id"]

    target_date = booked_start.date().isoformat()

    # The booking's own slot must show up as available for rescheduling (it would
    # otherwise conflict with itself under the normal booking-availability check).
    dates_resp = await client.get(
        f"/api/v1/bookings/{booking_id}/reschedule/dates",
        headers=student["headers"],
        params={"date_from": target_date, "date_to": target_date},
    )
    assert dates_resp.status_code == 200, dates_resp.text
    assert target_date in dates_resp.json()

    slots_resp = await client.get(
        f"/api/v1/bookings/{booking_id}/reschedule/slots",
        headers=student["headers"],
        params={"date": target_date},
    )
    assert slots_resp.status_code == 200, slots_resp.text
    own_slot = next(s for s in slots_resp.json() if s["start_at"] == booked_start.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"))
    assert own_slot["available"] is True

    # A student who doesn't own the booking cannot browse its reschedule availability.
    forbidden = await client.get(
        f"/api/v1/bookings/{booking_id}/reschedule/slots",
        headers=outsider["headers"],
        params={"date": target_date},
    )
    assert forbidden.status_code == 403


async def test_recurring_series_generates_future_occurrences_and_can_be_stopped(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tutor = await _setup_tutor(client, "book-tutor6@example.com")
    student = await _register(client, "book-student6@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "repeat_weekly": True,
        },
    )
    assert resp.status_code == 201, resp.text
    series_id = resp.json()["recurring_series_id"]
    assert series_id is not None

    student_list = (await client.get("/api/v1/bookings/me", headers=student["headers"])).json()
    series_bookings = [b for b in student_list if b["recurring_series_id"] == series_id]
    # The originally requested booking plus RECURRING_WEEKS_AHEAD generated ones.
    assert len(series_bookings) == 1 + booking_service.RECURRING_WEEKS_AHEAD

    stop_resp = await client.post(f"/api/v1/bookings/series/{series_id}/stop", headers=student["headers"])
    assert stop_resp.status_code == 200
    assert stop_resp.json()["is_active"] is False

    result = await db_session.execute(select(RecurringSeries).where(RecurringSeries.id == uuid.UUID(series_id)))
    series = result.scalar_one()
    further = await booking_service.generate_recurring_occurrences(
        db_session, series, initiated_by="student", anchor_date=dt.date.today()
    )
    assert further == []


async def test_list_my_recurring_series_shows_enriched_details_and_drops_stopped(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor6b@example.com")
    student = await _register(client, "book-student6b@example.com", "student")

    start_at = _next_weekday_datetime(0, 9)
    resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "repeat_weekly": True,
        },
    )
    series_id = resp.json()["recurring_series_id"]

    list_resp = await client.get("/api/v1/bookings/series/me", headers=student["headers"])
    assert list_resp.status_code == 200, list_resp.text
    series_list = list_resp.json()
    assert len(series_list) == 1
    assert series_list[0]["id"] == series_id
    assert series_list[0]["weekday"] == 0
    assert series_list[0]["lesson_type_name"] == "Занятие"
    assert series_list[0]["tutor_display_name"] == tutor["user"]["display_name"]

    await client.post(f"/api/v1/bookings/series/{series_id}/stop", headers=student["headers"])
    after_stop = (await client.get("/api/v1/bookings/series/me", headers=student["headers"])).json()
    assert after_stop == []


async def test_tutor_manual_block_and_crud(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor7@example.com")
    student = await _register(client, "book-student7@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    end_at = start_at + dt.timedelta(hours=1)
    block_resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={"start_at": start_at.isoformat(), "end_at": end_at.isoformat(), "notes": "личное дело"},
    )
    assert block_resp.status_code == 201, block_resp.text
    block = block_resp.json()
    assert block["is_manual_block"] is True
    assert block["student_id"] is None

    # A conflicting manual block should be rejected.
    conflict_resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={"start_at": start_at.isoformat(), "end_at": end_at.isoformat()},
    )
    assert conflict_resp.status_code == 409

    # Tutor attaches a student to the reserve via PATCH.
    patch_resp = await client.patch(
        f"/api/v1/bookings/{block['id']}",
        headers=tutor["headers"],
        json={"student_id": student["user"]["id"]},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["is_manual_block"] is False
    assert patch_resp.json()["student_id"] == student["user"]["id"]

    delete_resp = await client.delete(f"/api/v1/bookings/{block['id']}", headers=tutor["headers"])
    assert delete_resp.status_code == 204

    tutor_list = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    assert all(b["id"] != block["id"] for b in tutor_list)


async def test_apply_link_to_student_propagates_to_other_scheduled_bookings(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor8@example.com")
    student = await _register(client, "book-student8@example.com", "student")
    other_student = await _register(client, "book-student8b@example.com", "student")

    async def _create_block(weekday: int, student_id: str | None) -> dict:
        start_at = _next_weekday_datetime(weekday, 10)
        end_at = start_at + dt.timedelta(hours=1)
        resp = await client.post(
            "/api/v1/bookings/manual",
            headers=tutor["headers"],
            json={"student_id": student_id, "start_at": start_at.isoformat(), "end_at": end_at.isoformat()},
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    booking1 = await _create_block(0, student["user"]["id"])
    booking2 = await _create_block(1, student["user"]["id"])
    booking3 = await _create_block(2, student["user"]["id"])
    other_students_booking = await _create_block(3, other_student["user"]["id"])

    # Cancel booking3 first - a cancelled booking must NOT receive the propagated link.
    await client.post(f"/api/v1/bookings/{booking3['id']}/cancel", headers=tutor["headers"], json={})

    patch_resp = await client.patch(
        f"/api/v1/bookings/{booking1['id']}",
        headers=tutor["headers"],
        json={"meeting_link": "https://meet.example.com/permanent", "apply_link_to_student": True},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["meeting_link"] == "https://meet.example.com/permanent"

    updated_booking2 = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    by_id = {b["id"]: b for b in updated_booking2}
    assert by_id[booking2["id"]]["meeting_link"] == "https://meet.example.com/permanent"
    # Cancelled sibling is untouched.
    assert by_id[booking3["id"]]["meeting_link"] is None
    # A different student's booking is untouched.
    assert by_id[other_students_booking["id"]]["meeting_link"] is None


async def test_meeting_link_update_without_apply_flag_stays_scoped_to_one_booking(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "book-tutor9@example.com")
    student = await _register(client, "book-student9@example.com", "student")

    async def _create_block(weekday: int) -> dict:
        start_at = _next_weekday_datetime(weekday, 10)
        end_at = start_at + dt.timedelta(hours=1)
        resp = await client.post(
            "/api/v1/bookings/manual",
            headers=tutor["headers"],
            json={"student_id": student["user"]["id"], "start_at": start_at.isoformat(), "end_at": end_at.isoformat()},
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    booking1 = await _create_block(0)
    booking2 = await _create_block(1)

    await client.patch(
        f"/api/v1/bookings/{booking1['id']}",
        headers=tutor["headers"],
        json={"meeting_link": "https://meet.example.com/one-off"},
    )

    tutor_list = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    by_id = {b["id"]: b for b in tutor_list}
    assert by_id[booking1["id"]]["meeting_link"] == "https://meet.example.com/one-off"
    assert by_id[booking2["id"]]["meeting_link"] is None


async def test_tutor_can_cancel_and_reschedule_without_policy_limits(client: AsyncClient) -> None:
    # High policy thresholds that would block a student outright - a tutor managing
    # their own schedule isn't subject to them.
    tutor = await _setup_tutor(
        client,
        "book-tutor8@example.com",
        cancel_min_hours_before=48,
        reschedule_min_hours_before=48,
    )
    student = await _register(client, "book-student8@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    create_resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor["id"], "lesson_type_id": tutor["lesson_type_id"], "start_at": start_at.isoformat()},
    )
    assert create_resp.status_code == 201, create_resp.text
    booking_id = create_resp.json()["id"]

    new_start = _next_weekday_datetime(0, 15)
    resched_resp = await client.post(
        f"/api/v1/bookings/{booking_id}/reschedule",
        headers=tutor["headers"],
        json={"new_start_at": new_start.isoformat()},
    )
    assert resched_resp.status_code == 200, resched_resp.text
    new_booking = resched_resp.json()
    assert new_booking["status"] == "scheduled"
    assert new_booking["student_display_name"] is not None  # tutor-facing shape, not student-facing

    tutor_list = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    by_id = {b["id"]: b for b in tutor_list}
    assert by_id[booking_id]["status"] == "rescheduled"
    assert by_id[booking_id]["cancelled_by"] == "tutor"

    cancel_resp = await client.post(
        f"/api/v1/bookings/{new_booking['id']}/cancel", headers=tutor["headers"], json={"reason": None}
    )
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["status"] == "cancelled_by_tutor"


async def test_tutor_cannot_cancel_or_reschedule_other_tutors_booking(client: AsyncClient) -> None:
    tutor_a = await _setup_tutor(client, "book-tutorC@example.com")
    tutor_b = await _setup_tutor(client, "book-tutorD@example.com")
    student = await _register(client, "book-student9@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    create_resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={"tutor_id": tutor_a["id"], "lesson_type_id": tutor_a["lesson_type_id"], "start_at": start_at.isoformat()},
    )
    booking_id = create_resp.json()["id"]

    cancel_resp = await client.post(
        f"/api/v1/bookings/{booking_id}/cancel", headers=tutor_b["headers"], json={"reason": None}
    )
    assert cancel_resp.status_code == 403

    reschedule_resp = await client.post(
        f"/api/v1/bookings/{booking_id}/reschedule",
        headers=tutor_b["headers"],
        json={"new_start_at": (start_at + dt.timedelta(hours=2)).isoformat()},
    )
    assert reschedule_resp.status_code == 403


async def test_tutor_cannot_modify_other_tutors_booking(client: AsyncClient) -> None:
    tutor_a = await _setup_tutor(client, "book-tutorA@example.com")
    tutor_b = await _setup_tutor(client, "book-tutorB@example.com")

    start_at = _next_weekday_datetime(0, 10)
    end_at = start_at + dt.timedelta(hours=1)
    block_resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor_a["headers"],
        json={"start_at": start_at.isoformat(), "end_at": end_at.isoformat()},
    )
    booking_id = block_resp.json()["id"]

    resp = await client.delete(f"/api/v1/bookings/{booking_id}", headers=tutor_b["headers"])
    assert resp.status_code == 403


async def test_tutor_reschedules_into_the_past_and_over_another_lesson(client: AsyncClient) -> None:
    """Правила переноса - это правила для ученика. У репетитора бывает необходимость
    поставить занятие и задним числом, и внакладку с другим: это его календарь."""
    tutor = await _setup_tutor(client, "tutor-free-reschedule@example.com")
    student = await _register(client, "tutor-free-reschedule-student@example.com", "student")

    booking = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": _next_weekday_datetime(0, 10).isoformat(),
            },
        )
    ).json()
    other_start = _next_weekday_datetime(0, 12)
    other = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": other_start.isoformat(),
            },
        )
    ).json()
    assert other["status"] == "scheduled"

    # В прошлое - вчера, в час, когда репетитор вообще не работает.
    yesterday = dt.datetime.combine(dt.date.today() - dt.timedelta(days=1), dt.time(7, 0), tzinfo=MSK)
    moved = await client.post(
        f"/api/v1/bookings/{booking['id']}/reschedule",
        headers=tutor["headers"],
        json={"new_start_at": yesterday.isoformat()},
    )
    assert moved.status_code == 200, moved.text
    assert dt.datetime.fromisoformat(moved.json()["start_at"]) == yesterday.astimezone(dt.timezone.utc)

    # И внакладку на уже существующее занятие.
    overlapped = await client.post(
        f"/api/v1/bookings/{moved.json()['id']}/reschedule",
        headers=tutor["headers"],
        json={"new_start_at": other_start.isoformat()},
    )
    assert overlapped.status_code == 200, overlapped.text


async def test_student_reschedule_still_obeys_the_rules(client: AsyncClient) -> None:
    """Обратная сторона: послабление сделано только для репетитора."""
    tutor = await _setup_tutor(client, "student-rules-tutor@example.com")
    student = await _register(client, "student-rules-student@example.com", "student")
    booking = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": _next_weekday_datetime(0, 10).isoformat(),
            },
        )
    ).json()

    yesterday = dt.datetime.combine(dt.date.today() - dt.timedelta(days=1), dt.time(10, 0), tzinfo=MSK)
    resp = await client.post(
        f"/api/v1/bookings/{booking['id']}/reschedule",
        headers=student["headers"],
        json={"new_start_at": yesterday.isoformat()},
    )
    assert resp.status_code == 409


async def test_tutor_changes_lesson_type_and_duration_while_rescheduling(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "retype-tutor@example.com")
    student = await _register(client, "retype-student@example.com", "student")
    long_type = (
        await client.post(
            "/api/v1/tutors/me/lesson-types",
            headers=tutor["headers"],
            json={"name": "Интенсив", "format": "individual", "duration_minutes": 120, "price": 2000},
        )
    ).json()

    booking = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": _next_weekday_datetime(0, 10).isoformat(),
            },
        )
    ).json()

    new_start = _next_weekday_datetime(0, 15, weeks_ahead=3)
    resp = await client.post(
        f"/api/v1/bookings/{booking['id']}/reschedule",
        headers=tutor["headers"],
        json={"new_start_at": new_start.isoformat(), "lesson_type_id": long_type["id"]},
    )
    assert resp.status_code == 200, resp.text
    moved = resp.json()
    assert moved["lesson_type_id"] == long_type["id"]
    assert moved["lesson_type_name"] == "Интенсив"
    span = dt.datetime.fromisoformat(moved["end_at"]) - dt.datetime.fromisoformat(moved["start_at"])
    assert span == dt.timedelta(minutes=120)

    # Разовая длительность перебивает длительность типа.
    custom = await client.post(
        f"/api/v1/bookings/{moved['id']}/reschedule",
        headers=tutor["headers"],
        json={"new_start_at": new_start.isoformat(), "duration_minutes": 45},
    )
    assert custom.status_code == 200, custom.text
    custom_span = dt.datetime.fromisoformat(custom.json()["end_at"]) - dt.datetime.fromisoformat(
        custom.json()["start_at"]
    )
    assert custom_span == dt.timedelta(minutes=45)


async def test_student_cannot_change_type_or_duration(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "student-retype-tutor@example.com")
    student = await _register(client, "student-retype-student@example.com", "student")
    booking = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": _next_weekday_datetime(0, 10).isoformat(),
            },
        )
    ).json()

    resp = await client.post(
        f"/api/v1/bookings/{booking['id']}/reschedule",
        headers=student["headers"],
        json={
            "new_start_at": _next_weekday_datetime(0, 11, weeks_ahead=3).isoformat(),
            "duration_minutes": 45,
        },
    )
    assert resp.status_code == 403


async def test_tutor_reschedule_grid_shows_every_day_and_marks_busy_slots(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "grid-tutor@example.com")
    student = await _register(client, "grid-student@example.com", "student")
    busy_start = _next_weekday_datetime(0, 12)
    booking = (
        await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": _next_weekday_datetime(0, 10).isoformat(),
            },
        )
    ).json()
    await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": busy_start.isoformat(),
        },
    )

    # Даты: репетитору отдаётся весь запрошенный диапазон, включая прошедшие дни и
    # выходные, когда он не работает.
    date_from = dt.date.today() - dt.timedelta(days=5)
    date_to = dt.date.today() + dt.timedelta(days=5)
    dates = (
        await client.get(
            f"/api/v1/bookings/{booking['id']}/reschedule/dates",
            headers=tutor["headers"],
            params={"date_from": date_from.isoformat(), "date_to": date_to.isoformat()},
        )
    ).json()
    assert len(dates) == 11
    assert dates[0] == date_from.isoformat()

    # Слоты: сетка шире рабочих часов (09:00-20:00 плюс запас), занятое помечено.
    slots = (
        await client.get(
            f"/api/v1/bookings/{booking['id']}/reschedule/slots",
            headers=tutor["headers"],
            params={"date": busy_start.date().isoformat()},
        )
    ).json()
    assert all(s["available"] for s in slots), "репетитору доступен любой слот"
    msk_hours = {dt.datetime.fromisoformat(s["start_at"]).astimezone(MSK).hour for s in slots}
    assert 7 in msk_hours and 21 in msk_hours, "сетка выходит за рабочие часы"

    busy = [s for s in slots if s["busy"]]
    assert busy, "занятое другим занятием время должно быть помечено"
    busy_msk = {dt.datetime.fromisoformat(s["start_at"]).astimezone(MSK).hour for s in busy}
    assert 12 in busy_msk


async def test_manual_booking_overlap_needs_confirmation(client: AsyncClient) -> None:
    """Пересечение по времени - вопрос, а не запрет: репетитор может настоять."""
    tutor = await _setup_tutor(client, "overlap-tutor1@example.com")
    student = await _register(client, "overlap-student1@example.com", "student")
    other = await _register(client, "overlap-student2@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    first = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=60)).isoformat(),
        },
    )
    assert first.status_code == 201, first.text

    overlapping = {
        "student_id": other["user"]["id"],
        "lesson_type_id": tutor["lesson_type_id"],
        "start_at": (start_at + dt.timedelta(minutes=30)).isoformat(),
        "end_at": (start_at + dt.timedelta(minutes=90)).isoformat(),
    }

    # Без подтверждения - отказ, но с перечислением того, с чем пересекается: без
    # этого репетитору нечего решать.
    resp = await client.post("/api/v1/bookings/manual", headers=tutor["headers"], json=overlapping)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "Время пересекается с" in detail
    # display_name собирается как "Фамилия Имя", а помощник регистрации кладёт в
    # фамилию роль - отсюда "student Test".
    assert "student Test" in detail

    # С подтверждением - создаётся, оба занятия остаются в расписании.
    resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={**overlapping, "allow_overlap": True},
    )
    assert resp.status_code == 201, resp.text

    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    assert len(bookings) == 2


async def test_manual_booking_conflict_lists_group_and_blocks(client: AsyncClient) -> None:
    """В перечислении должны быть и блоки времени, и групповые занятия - они тоже
    занимают время репетитора."""
    tutor = await _setup_tutor(client, "overlap-tutor2@example.com")
    start_at = _next_weekday_datetime(0, 10)

    block = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=60)).isoformat(),
        },
    )
    assert block.status_code == 201, block.text

    resp = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": (start_at + dt.timedelta(minutes=15)).isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=75)).isoformat(),
        },
    )
    assert resp.status_code == 409
    assert "блок времени" in resp.json()["detail"]


async def test_student_booking_still_refuses_busy_time(client: AsyncClient) -> None:
    """Послабление касается только репетитора: ученик занятое время выбрать не может."""
    tutor = await _setup_tutor(client, "overlap-tutor3@example.com")
    student = await _register(client, "overlap-student3@example.com", "student")
    other = await _register(client, "overlap-student4@example.com", "student")

    start_at = _next_weekday_datetime(0, 10)
    first = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
        },
    )
    assert first.status_code == 201, first.text

    resp = await client.post(
        "/api/v1/bookings",
        headers=other["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
        },
    )
    assert resp.status_code == 409


async def test_weekly_series_adopts_the_students_own_booking(client: AsyncClient) -> None:
    """Ученик записался сам и попросил сделать занятие еженедельным.

    Его же запись выглядела бы для сайта как пересечение по времени, и репетитору
    пришлось бы удалять её руками. Она должна становиться первым занятием серии.
    """
    tutor = await _setup_tutor(client, "adopt-tutor1@example.com")
    student = await _register(client, "adopt-student1@example.com", "student")
    start_at = _next_weekday_datetime(0, 10)

    own = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
        },
    )
    assert own.status_code == 201, own.text
    own_id = own.json()["id"]

    weekly = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=60)).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert weekly.status_code == 201, weekly.text
    # Это та же самая запись, а не вторая поверх неё.
    assert weekly.json()["id"] == own_id
    assert weekly.json()["recurring_series_id"] is not None

    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    at_that_time = [b for b in bookings if b["start_at"] == own.json()["start_at"]]
    assert len(at_that_time) == 1, "дубля быть не должно"
    assert len(bookings) > 1, "остальные недели серии должны появиться"

    series = (await client.get("/api/v1/bookings/series/tutor", headers=tutor["headers"])).json()
    assert len(series) == 1
    assert series[0]["student_id"] == student["user"]["id"]


async def test_weekly_series_adopts_several_of_the_students_bookings(client: AsyncClient) -> None:
    """Ученик мог записаться на несколько недель вперёд - все они уходят в серию."""
    tutor = await _setup_tutor(client, "adopt-tutor2@example.com")
    student = await _register(client, "adopt-student2@example.com", "student")
    first = _next_weekday_datetime(0, 10)
    second = first + dt.timedelta(weeks=1)

    for moment in (first, second):
        resp = await client.post(
            "/api/v1/bookings",
            headers=student["headers"],
            json={
                "tutor_id": tutor["id"],
                "lesson_type_id": tutor["lesson_type_id"],
                "start_at": moment.isoformat(),
            },
        )
        assert resp.status_code == 201, resp.text

    weekly = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": first.isoformat(),
            "end_at": (first + dt.timedelta(minutes=60)).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert weekly.status_code == 201, weekly.text

    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    starts = [b["start_at"] for b in bookings]
    assert len(starts) == len(set(starts)), "ни одной недели не должно задвоиться"
    # Обе прежние записи теперь в серии.
    in_series = [b for b in bookings if b["recurring_series_id"] is not None]
    assert len(in_series) == len(bookings)


async def test_weekly_series_still_refuses_someone_elses_time(client: AsyncClient) -> None:
    """Послабление касается только записи того же ученика в то же время."""
    tutor = await _setup_tutor(client, "adopt-tutor3@example.com")
    student = await _register(client, "adopt-student3@example.com", "student")
    other = await _register(client, "adopt-student4@example.com", "student")
    start_at = _next_weekday_datetime(0, 10)

    resp = await client.post(
        "/api/v1/bookings",
        headers=other["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text

    weekly = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=60)).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert weekly.status_code == 409
    assert "Время пересекается с" in weekly.json()["detail"]


async def _set_permanent_link(client: AsyncClient, tutor: dict, booking_id: str, link: str) -> None:
    resp = await client.patch(
        f"/api/v1/bookings/{booking_id}",
        headers=tutor["headers"],
        json={"meeting_link": link, "apply_link_to_student": True},
    )
    assert resp.status_code == 200, resp.text


async def test_permanent_link_covers_lessons_created_later(client: AsyncClient) -> None:
    """«Постоянная» ссылка должна оставаться постоянной.

    Раньше она лишь раскладывалась по уже существующим занятиям: вторая еженедельная
    серия (ученик занимается по средам и пятницам), следующие недели и записи, которые
    ученик делает сам, появлялись без ссылки, и репетитор вводил её заново.
    """
    tutor = await _setup_tutor(client, "link-tutor1@example.com")
    student = await _register(client, "link-student1@example.com", "student")
    await client.put(
        "/api/v1/tutors/me/availability",
        headers=tutor["headers"],
        json={"intervals": [
            {"weekday": 0, "start_time": "09:00:00", "end_time": "20:00:00"},
            {"weekday": 2, "start_time": "09:00:00", "end_time": "20:00:00"},
        ]},
    )

    # Понедельничная серия и постоянная ссылка на ней.
    monday = _next_weekday_datetime(0, 10)
    first = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": monday.isoformat(),
            "repeat_weekly": True,
        },
    )
    assert first.status_code == 201, first.text
    await _set_permanent_link(client, tutor, first.json()["id"], "https://meet.example.com/room")

    # Вторая серия - по средам, заведена уже после включения опции.
    wednesday = _next_weekday_datetime(2, 10)
    second = await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": wednesday.isoformat(),
            "end_at": (wednesday + dt.timedelta(minutes=60)).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert second.status_code == 201, second.text

    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    with_student = [b for b in bookings if b["student_id"] == student["user"]["id"]]
    assert len(with_student) > 2, "должны быть занятия обеих серий"
    assert all(b["meeting_link"] == "https://meet.example.com/room" for b in with_student), (
        "ссылка должна быть одинаковой у всех занятий с этим учеником"
    )


async def test_permanent_link_applies_to_students_new_booking(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "link-tutor2@example.com")
    student = await _register(client, "link-student2@example.com", "student")

    first_at = _next_weekday_datetime(0, 10)
    first = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": first_at.isoformat(),
        },
    )
    await _set_permanent_link(client, tutor, first.json()["id"], "https://meet.example.com/room")

    # Ученик записывается сам уже после того, как ссылку сделали постоянной.
    later = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": (first_at + dt.timedelta(weeks=2)).isoformat(),
        },
    )
    assert later.status_code == 201, later.text
    assert later.json()["meeting_link"] == "https://meet.example.com/room"


async def test_link_without_the_checkbox_stays_on_one_lesson(client: AsyncClient) -> None:
    """Без галочки ссылка разовая - и на будущие занятия не распространяется."""
    tutor = await _setup_tutor(client, "link-tutor3@example.com")
    student = await _register(client, "link-student3@example.com", "student")

    first_at = _next_weekday_datetime(0, 10)
    first = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": first_at.isoformat(),
        },
    )
    resp = await client.patch(
        f"/api/v1/bookings/{first.json()['id']}",
        headers=tutor["headers"],
        json={"meeting_link": "https://meet.example.com/once"},
    )
    assert resp.status_code == 200, resp.text

    later = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": (first_at + dt.timedelta(weeks=2)).isoformat(),
        },
    )
    assert later.json()["meeting_link"] is None


async def _series_bookings(db_session: AsyncSession, series_id: uuid.UUID) -> list[Booking]:
    result = await db_session.execute(
        select(Booking).where(Booking.recurring_series_id == series_id).order_by(Booking.start_at)
    )
    return list(result.scalars().all())


async def _create_weekly_series(client: AsyncClient, suffix: str) -> tuple[dict, dict, uuid.UUID]:
    tutor = await _setup_tutor(client, f"topup-tutor{suffix}@example.com")
    student = await _register(client, f"topup-student{suffix}@example.com", "student")
    resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": _next_weekday_datetime(0, 10).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert resp.status_code == 201, resp.text
    return tutor, student, uuid.UUID(resp.json()["recurring_series_id"])


async def test_top_up_restores_the_eight_week_horizon(client: AsyncClient, db_session: AsyncSession) -> None:
    """Занятия серии создавались один раз, и горизонт таял с каждой неделей: через два
    месяца у ученика впереди не оставалось ничего, хотя серия активна."""
    _, _, series_id = await _create_weekly_series(client, "1")

    # Имитируем прожитые недели: оставляем только первые два занятия серии.
    bookings = await _series_bookings(db_session, series_id)
    for booking in bookings[2:]:
        await db_session.delete(booking)
    await db_session.commit()
    horizon_before = ensure_aware((await _series_bookings(db_session, series_id))[-1].start_at)

    stats = await booking_service.top_up_active_series(db_session)
    assert stats["created"] > 0

    after = await _series_bookings(db_session, series_id)
    horizon_after = ensure_aware(after[-1].start_at)
    assert horizon_after > horizon_before
    expected = utcnow() + dt.timedelta(weeks=booking_service.RECURRING_WEEKS_AHEAD - 1)
    assert horizon_after >= expected
    # Ни одной сдвоенной недели и ни одного занятия не в свой день недели.
    starts = [b.start_at for b in after]
    assert len(starts) == len(set(starts))
    assert {ensure_aware(s).astimezone(MSK).weekday() for s in starts} == {0}

    # Повторный запуск ничего не добавляет - окно уже полное.
    assert (await booking_service.top_up_active_series(db_session))["created"] == 0


async def test_top_up_never_creates_lessons_in_the_past(client: AsyncClient, db_session: AsyncSession) -> None:
    """Серия могла простаивать месяцами: отсчёт идёт от ближайшей будущей недели, а не
    от последнего занятия, иначе догоняющие записи появились бы задним числом."""
    _, _, series_id = await _create_weekly_series(client, "2")

    for booking in await _series_bookings(db_session, series_id):
        booking.start_at = booking.start_at - dt.timedelta(weeks=12)
        booking.end_at = booking.end_at - dt.timedelta(weeks=12)
    await db_session.commit()

    await booking_service.top_up_active_series(db_session)

    now = utcnow()
    created = [b for b in await _series_bookings(db_session, series_id) if ensure_aware(b.start_at) > now]
    assert created, "серия должна продлиться вперёд"
    assert {ensure_aware(b.start_at).astimezone(MSK).weekday() for b in created} == {0}


async def test_top_up_leaves_stopped_series_alone(client: AsyncClient, db_session: AsyncSession) -> None:
    _, student, series_id = await _create_weekly_series(client, "3")
    await client.post(f"/api/v1/bookings/series/{series_id}/stop", headers=student["headers"])

    before = len(await _series_bookings(db_session, series_id))
    stats = await booking_service.top_up_active_series(db_session)

    assert stats["created"] == 0
    assert len(await _series_bookings(db_session, series_id)) == before


async def test_top_up_warns_the_tutor_once_when_a_series_cannot_extend(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Серия, которой некуда расти, умирала тихо: недели пропускались каждый день, и
    заметить это можно было, только увидев пустое расписание через месяц."""
    tutor, _, series_id = await _create_weekly_series(client, "4")

    bookings = await _series_bookings(db_session, series_id)
    for booking in bookings[1:]:
        await db_session.delete(booking)
    await db_session.commit()

    # Репетитор убрал этот день из расписания - самостоятельная запись ученика в него
    # больше не попадает, и продлевать серию некуда.
    await client.put(
        "/api/v1/tutors/me/availability",
        headers=tutor["headers"],
        json={"intervals": [{"weekday": 2, "start_time": "09:00:00", "end_time": "20:00:00"}]},
    )

    stats = await booking_service.top_up_active_series(db_session)
    assert stats["created"] == 0
    assert stats["stalled"] == 1

    tutor_user_id = uuid.UUID(tutor["user"]["id"])
    notifications = (
        await db_session.execute(
            select(SystemNotification).where(
                SystemNotification.user_id == tutor_user_id,
                SystemNotification.event_type == SystemNotificationEvent.RECURRING_SERIES_STALLED.value,
            )
        )
    ).scalars().all()
    assert len(notifications) == 1
    # Серия заведена на понедельник - день и время должны быть в тексте.
    assert "понедельник" in notifications[0].body
    assert "10:00" in notifications[0].body

    # Следующий прогон (задача ежедневная) не повторяет то же самое уведомление.
    await booking_service.top_up_active_series(db_session)
    repeated = await db_session.execute(
        select(func.count())
        .select_from(SystemNotification)
        .where(
            SystemNotification.user_id == tutor_user_id,
            SystemNotification.event_type == SystemNotificationEvent.RECURRING_SERIES_STALLED.value,
        )
    )
    assert repeated.scalar_one() == 1

    # Время вернули в расписание - серия продолжается, и предупредить о следующей
    # остановке можно снова.
    await client.put(
        "/api/v1/tutors/me/availability",
        headers=tutor["headers"],
        json={"intervals": [{"weekday": 0, "start_time": "09:00:00", "end_time": "20:00:00"}]},
    )
    stats = await booking_service.top_up_active_series(db_session)
    assert stats["created"] > 0

    series = (
        await db_session.execute(select(RecurringSeries).where(RecurringSeries.id == series_id))
    ).scalar_one()
    await db_session.refresh(series)
    assert series.stall_notified_at is None


async def test_weekly_repeat_warns_immediately_when_no_week_fits(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Слот свободен на выбранную дату, но занят на всех следующих неделях: галочка
    «еженедельно» молча создавала одно занятие, ученик считал себя записанным надолго,
    а репетитор узнавал об этом через месяц пустого расписания."""
    tutor = await _setup_tutor(client, "weekly-warn-tutor@example.com")
    first = await _register(client, "weekly-warn-first@example.com", "student")
    second = await _register(client, "weekly-warn-second@example.com", "student")

    # Серия первого ученика начинается через две недели и занимает это время дальше.
    resp = await client.post(
        "/api/v1/bookings",
        headers=first["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": _next_weekday_datetime(0, 10, weeks_ahead=2).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["recurring_created"] == booking_service.RECURRING_WEEKS_AHEAD

    # Второй ученик записывается на неделю раньше - эта дата свободна, а все
    # последующие заняты серией первого.
    resp = await client.post(
        "/api/v1/bookings",
        headers=second["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": _next_weekday_datetime(0, 10, weeks_ahead=1).isoformat(),
            "repeat_weekly": True,
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["recurring_created"] == 0, "повторов нет - ученику надо сказать сразу"
    # И занятие не числится еженедельным: раньше оно оставалось в серии-однодневке и
    # показывалось «еженедельно» и в расписании, и во вкладке «Ученики».
    assert resp.json()["recurring_series_id"] is None
    series = (await client.get("/api/v1/bookings/series/tutor", headers=tutor["headers"])).json()
    assert [row["student_id"] for row in series] == [first["user"]["id"]]

    notifications = (
        await db_session.execute(
            select(SystemNotification).where(
                SystemNotification.user_id == uuid.UUID(tutor["user"]["id"]),
                SystemNotification.event_type == SystemNotificationEvent.RECURRING_SERIES_NOT_STARTED.value,
            )
        )
    ).scalars().all()
    assert len(notifications) == 1

    # Ночная задача продления не повторяет то, что уже сказано при записи.
    stats = await booking_service.top_up_active_series(db_session)
    assert stats["stalled"] == 0


async def _student_books(client: AsyncClient, tutor: dict, student: dict, start_at: dt.datetime, weekly: bool = False):
    resp = await client.post(
        "/api/v1/bookings",
        headers=student["headers"],
        json={
            "tutor_id": tutor["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "repeat_weekly": weekly,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _tutor_weekly(client: AsyncClient, tutor: dict, student: dict, start_at: dt.datetime):
    return await client.post(
        "/api/v1/bookings/manual",
        headers=tutor["headers"],
        json={
            "student_id": student["user"]["id"],
            "lesson_type_id": tutor["lesson_type_id"],
            "start_at": start_at.isoformat(),
            "end_at": (start_at + dt.timedelta(minutes=60)).isoformat(),
            "repeat_weekly": True,
        },
    )


async def test_tutor_confirms_overlap_on_later_week(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "weekly-overlap-tutor@example.com")
    blocker = await _register(client, "weekly-overlap-blocker@example.com", "student")
    student = await _register(client, "weekly-overlap-student@example.com", "student")
    start = _next_weekday_datetime(0, 10, weeks_ahead=1)
    occupied = start + dt.timedelta(weeks=1)
    await _student_books(client, tutor, blocker, occupied)
    payload = {
        "student_id": student["user"]["id"],
        "lesson_type_id": tutor["lesson_type_id"],
        "start_at": start.isoformat(),
        "end_at": (start + dt.timedelta(hours=1)).isoformat(),
        "repeat_weekly": True,
        "allow_overlap": False,
    }

    url = "/api/v1/bookings/manual"
    preview = await client.post(url, headers=tutor["headers"], json=payload)
    assert preview.status_code == 409, preview.text
    assert preview.json()["detail"]["code"] == "series_overlap"
    assert len(preview.json()["detail"]["conflicts"]) == 1
    bookings_url = "/api/v1/bookings/tutor/me"
    assert len((await client.get(bookings_url, headers=tutor["headers"])).json()) == 1

    payload["allow_overlap"] = True
    confirmed = await client.post(url, headers=tutor["headers"], json=payload)
    assert confirmed.status_code == 201, confirmed.text
    bookings = (await client.get(bookings_url, headers=tutor["headers"])).json()
    overlapping_students = {
        booking["student_id"] for booking in bookings
        if dt.datetime.fromisoformat(booking["start_at"]) == occupied
    }
    assert overlapping_students == {blocker["user"]["id"], student["user"]["id"]}


async def test_tutor_turns_on_weekly_after_the_students_repeat_failed(client: AsyncClient) -> None:
    """Ученик отметил «еженедельно», а следующие недели оказались заняты. Потом
    репетитор освобождает время и включает повтор сам - раньше это упиралось в
    «пересекается с этим же учеником»: занятие числилось за мёртвой серией."""
    tutor = await _setup_tutor(client, "revive-tutor@example.com")
    blocker = await _register(client, "revive-blocker@example.com", "student")
    student = await _register(client, "revive-student@example.com", "student")
    start_at = _next_weekday_datetime(0, 10, weeks_ahead=1)

    blocker_series = await _student_books(client, tutor, blocker, start_at + dt.timedelta(weeks=1), weekly=True)
    own = await _student_books(client, tutor, student, start_at, weekly=True)
    assert own["recurring_created"] == 0
    assert own["recurring_series_id"] is None

    stop = await client.post(
        f"/api/v1/bookings/series/{blocker_series['recurring_series_id']}/stop", headers=tutor["headers"]
    )
    assert stop.status_code == 200, stop.text
    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    for b in bookings:
        if b["student_id"] == blocker["user"]["id"] and b["status"] == "scheduled":
            await client.post(f"/api/v1/bookings/{b['id']}/cancel", headers=tutor["headers"], json={})

    weekly = await _tutor_weekly(client, tutor, student, start_at)
    assert weekly.status_code == 201, weekly.text
    assert weekly.json()["id"] == own["id"]
    assert weekly.json()["recurring_created"] > 0


async def test_weekly_can_be_turned_on_again_after_being_stopped(client: AsyncClient) -> None:
    """Занятия остановленной серии остаются в расписании; включить повтор снова в то
    же время - не пересечение, а те же занятия."""
    tutor = await _setup_tutor(client, "again-tutor@example.com")
    student = await _register(client, "again-student@example.com", "student")
    start_at = _next_weekday_datetime(0, 10)

    first = await _tutor_weekly(client, tutor, student, start_at)
    assert first.status_code == 201, first.text
    series_id = first.json()["recurring_series_id"]
    await client.post(f"/api/v1/bookings/series/{series_id}/stop", headers=tutor["headers"])

    again = await _tutor_weekly(client, tutor, student, start_at)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["recurring_series_id"] not in (None, series_id)

    bookings = (await client.get("/api/v1/bookings/tutor/me", headers=tutor["headers"])).json()
    starts = [b["start_at"] for b in bookings if b["status"] == "scheduled"]
    assert len(starts) == len(set(starts)), "недели не задваиваются"
    active = (await client.get("/api/v1/bookings/series/tutor", headers=tutor["headers"])).json()
    assert len(active) == 1


async def test_weekly_refuses_the_same_student_at_another_time(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "othertime-tutor@example.com")
    student = await _register(client, "othertime-student@example.com", "student")
    start_at = _next_weekday_datetime(0, 10)
    await _student_books(client, tutor, student, start_at)

    weekly = await _tutor_weekly(client, tutor, student, start_at + dt.timedelta(minutes=30))
    assert weekly.status_code == 409
    assert "Время пересекается с" in weekly.json()["detail"]


async def test_weekly_on_top_of_an_active_series_says_so(client: AsyncClient) -> None:
    tutor = await _setup_tutor(client, "dup-series-tutor@example.com")
    student = await _register(client, "dup-series-student@example.com", "student")
    start_at = _next_weekday_datetime(0, 10)
    assert (await _tutor_weekly(client, tutor, student, start_at)).status_code == 201

    again = await _tutor_weekly(client, tutor, student, start_at)
    assert again.status_code == 409
    assert "уже еженедельное" in again.json()["detail"]
