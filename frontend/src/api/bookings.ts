import { apiClient } from "@/api/client";
import type { Booking, RecurringSeriesDetail } from "@/types/booking";
import type { Slot } from "@/types/tutor";

export async function createBooking(payload: {
  tutor_id: string;
  lesson_type_id: string;
  start_at: string;
  repeat_weekly: boolean;
}) {
  const { data } = await apiClient.post<Booking>("/bookings", payload);
  return data;
}

export async function listMyBookings() {
  const { data } = await apiClient.get<Booking[]>("/bookings/me");
  return data;
}

export async function cancelBooking(id: string, reason?: string) {
  const { data } = await apiClient.post<Booking>(`/bookings/${id}/cancel`, { reason: reason ?? null });
  return data;
}

// lessonTypeId и durationMinutes принимает только репетитор - см. backend
// booking_service.reschedule_booking, у ученика они дают 403.
export async function rescheduleBooking(
  id: string,
  newStartAt: string,
  options: { lessonTypeId?: string | null; durationMinutes?: number | null } = {},
) {
  const { data } = await apiClient.post<Booking>(`/bookings/${id}/reschedule`, {
    new_start_at: newStartAt,
    lesson_type_id: options.lessonTypeId ?? null,
    duration_minutes: options.durationMinutes ?? null,
  });
  return data;
}

export async function getRescheduleDates(bookingId: string, dateFrom: string, dateTo: string) {
  const { data } = await apiClient.get<string[]>(`/bookings/${bookingId}/reschedule/dates`, {
    params: { date_from: dateFrom, date_to: dateTo },
  });
  return data;
}

// durationMinutes нужен, когда репетитор поменял тип занятия или длительность:
// сетку слотов надо строить уже под новую длину.
export async function getRescheduleSlots(bookingId: string, date: string, durationMinutes?: number | null) {
  const { data } = await apiClient.get<Slot[]>(`/bookings/${bookingId}/reschedule/slots`, {
    params: { date, duration_minutes: durationMinutes ?? undefined },
  });
  return data;
}

export async function stopSeries(seriesId: string) {
  const { data } = await apiClient.post(`/bookings/series/${seriesId}/stop`);
  return data;
}

export async function listMyRecurringSeries() {
  const { data } = await apiClient.get<RecurringSeriesDetail[]>("/bookings/series/me");
  return data;
}

export async function createManualBooking(payload: {
  student_id?: string | null;
  lesson_type_id?: string | null;
  start_at: string;
  end_at: string;
  meeting_link?: string | null;
  notes?: string | null;
  repeat_weekly?: boolean;
  // Ставится вторым запросом, после того как сервер перечислил пересечения, а
  // репетитор подтвердил, что занятие всё равно нужно поставить.
  allow_overlap?: boolean;
}) {
  const { data } = await apiClient.post<Booking>("/bookings/manual", payload);
  return data;
}

export async function listTutorBookings() {
  const { data } = await apiClient.get<Booking[]>("/bookings/tutor/me");
  return data;
}

export async function updateBooking(id: string, payload: Partial<Booking> & { apply_link_to_student?: boolean }) {
  const { data } = await apiClient.patch<Booking>(`/bookings/${id}`, payload);
  return data;
}

export async function deleteBooking(id: string) {
  await apiClient.delete(`/bookings/${id}`);
}

export async function setBookingOutcome(id: string, outcome: string) {
  const { data } = await apiClient.patch<Booking>(`/bookings/${id}/outcome`, { outcome });
  return data;
}

export interface TutorRecurringSeries {
  id: string;
  tutor_id: string;
  student_id: string;
  lesson_type_id: string;
  weekday: number;
  start_time: string;
  is_active: boolean;
  lesson_type_name: string;
  student_display_name: string;
  /** Ближайшие недели, где занятия серии нет: время занято другой записью или группой. */
  skipped_weeks: { date: string; conflicts: string[] }[];
}

/** Действующие еженедельные серии репетитора - блок «Ученики» в статистике. */
export async function listTutorRecurringSeries() {
  const { data } = await apiClient.get<TutorRecurringSeries[]>("/bookings/series/tutor");
  return data;
}
