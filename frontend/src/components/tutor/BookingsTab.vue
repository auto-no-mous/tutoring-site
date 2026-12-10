<script setup lang="ts">
import axios from "axios";
import { CalendarDays, List } from "lucide-vue-next";
import { computed, onMounted, ref, watch } from "vue";

import { createManualBooking, listTutorBookings, setBookingOutcome } from "@/api/bookings";
import { createOccurrence, listMyGroupOccurrences, listMyGroups } from "@/api/groups";
import { getMyStudentsHomeworkStatus } from "@/api/homework";
import {
  createManagedStudent,
  getManualBookingDates,
  getManualBookingSlots,
  getMyLessonTypes,
  getMyStudents,
} from "@/api/tutors";
import { listMyWhiteboards, type Whiteboard } from "@/api/whiteboards";
import BookingCard from "@/components/BookingCard.vue";
import BookingScheduleGroups from "@/components/BookingScheduleGroups.vue";
import RescheduleModal from "@/components/RescheduleModal.vue";
import BookingDetailsModal from "@/components/tutor/BookingDetailsModal.vue";
import BookingsWeekGrid from "@/components/tutor/BookingsWeekGrid.vue";
import GroupOccurrenceDetailsModal from "@/components/tutor/GroupOccurrenceDetailsModal.vue";
import TutorGroupOccurrenceCard from "@/components/tutor/TutorGroupOccurrenceCard.vue";
import { useToastStore } from "@/stores/toast";
import { apiErrorMessage } from "@/utils/apiError";
import type { Booking } from "@/types/booking";
import type { Group, TutorGroupOccurrence, TutorScheduleItem } from "@/types/group";
import type { LessonType, Slot, TutorStudent } from "@/types/tutor";
import { addDaysIso, formatDate, formatDateTimeWithMsk, formatMskTime, formatTime, mskDateTimeToUtcIso, todayIso } from "@/utils/time";
import { groupByWeekAndDay, groupIntoCalendarWeeks, isBeforeToday } from "@/utils/scheduleGrouping";

const toast = useToastStore();

const bookings = ref<Booking[]>([]);
// Занятия групп живут отдельно от записей, но в расписании стоят вперемешку с ними:
// раньше вкладка читала только записи, и групповых занятий здесь не было вовсе.
const groupOccurrences = ref<TutorGroupOccurrence[]>([]);
// Один запрос на всю вкладку: доски привязаны к паре репетитор-ученик, и у десятка
// занятий с одним учеником они одни и те же.
const whiteboards = ref<Whiteboard[]>([]);

function boardsForStudent(studentId: string | null): Whiteboard[] {
  if (!studentId) return [];
  return whiteboards.value.filter((board) => board.student_id === studentId);
}

function boardsForGroup(groupId: string): Whiteboard[] {
  return whiteboards.value.filter((board) => board.group_id === groupId);
}

async function loadWhiteboards(): Promise<void> {
  whiteboards.value = await listMyWhiteboards();
}
const homeworkStatusByStudent = ref<Record<string, string>>({});
const showForm = ref(false);
const error = ref("");
const reschedulingBooking = ref<Booking | null>(null);

// --- Student/group picker --------------------------------------------------------

const students = ref<TutorStudent[]>([]);
const groups = ref<Group[]>([]);
const lessonTypes = ref<LessonType[]>([]);
const selectedKey = ref(""); // "" = <Пусто> (personal time block)

// Отдельное значение в том же списке: ученика, который не хочет регистрироваться,
// заводит сам репетитор прямо в форме записи.
const NEW_STUDENT_KEY = "new-student";
const newStudentLastName = ref("");
const newStudentFirstName = ref("");
const newStudentPatronymic = ref("");
const newStudentGrade = ref<number | null>(null);
const isCreatingStudent = ref(false);

async function createStudentInline(): Promise<void> {
  error.value = "";
  isCreatingStudent.value = true;
  try {
    const created = await createManagedStudent({
      first_name: newStudentFirstName.value.trim(),
      last_name: newStudentLastName.value.trim(),
      patronymic: newStudentPatronymic.value.trim() || null,
      grade: newStudentGrade.value,
    });
    students.value.push(created);
    selectedKey.value = `student:${created.id}`;
    newStudentLastName.value = "";
    newStudentFirstName.value = "";
    newStudentPatronymic.value = "";
    newStudentGrade.value = null;
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось создать ученика");
  } finally {
    isCreatingStudent.value = false;
  }
}

interface PickerEntry {
  key: string;
  label: string;
  recencyMs: number;
  kind: "student" | "group";
  id: string;
}

function studentLabel(student: TutorStudent): string {
  const name = `${student.last_name} ${student.first_name}`.trim();
  return student.grade ? `${name}, ${student.grade}-й класс` : name;
}

// Sorted most-recently-worked-with first: students by their last lesson, groups by
// when they were created (groups have no "last session" concept exposed yet).
const pickerEntries = computed<PickerEntry[]>(() => {
  const studentEntries: PickerEntry[] = students.value.map((s) => ({
    key: `student:${s.id}`,
    label: studentLabel(s),
    recencyMs: s.last_lesson_at ? new Date(s.last_lesson_at).getTime() : 0,
    kind: "student",
    id: s.id,
  }));
  const groupEntries: PickerEntry[] = groups.value.map((g) => ({
    key: `group:${g.id}`,
    label: `Группа ${g.name}`,
    recencyMs: new Date(g.created_at).getTime(),
    kind: "group",
    id: g.id,
  }));
  return [...studentEntries, ...groupEntries].sort((a, b) => b.recencyMs - a.recencyMs);
});

const selectedEntry = computed(() => pickerEntries.value.find((e) => e.key === selectedKey.value) ?? null);
const isGroupSelected = computed(() => selectedEntry.value?.kind === "group");

// --- Duration ----------------------------------------------------------------------

const CUSTOM_DURATION = "custom";
const durationSelection = ref<string>(CUSTOM_DURATION);
const customDurationMinutes = ref(60);

const standardDurations = computed(() => {
  const set = new Set(lessonTypes.value.map((t) => t.duration_minutes));
  return Array.from(set).sort((a, b) => a - b);
});

const effectiveDuration = computed(() =>
  durationSelection.value === CUSTOM_DURATION ? customDurationMinutes.value : Number(durationSelection.value),
);

// Picking a group pre-fills its own lesson type's duration - still overridable, just a
// sensible default instead of forcing the tutor to look it up.
watch(selectedEntry, (entry) => {
  if (entry?.kind !== "group") return;
  const group = groups.value.find((g) => g.id === entry.id);
  const lessonType = group ? lessonTypes.value.find((t) => t.id === group.lesson_type_id) : undefined;
  if (!lessonType) return;
  if (standardDurations.value.includes(lessonType.duration_minutes)) {
    durationSelection.value = String(lessonType.duration_minutes);
  } else {
    durationSelection.value = CUSTOM_DURATION;
    customDurationMinutes.value = lessonType.duration_minutes;
  }
});

// --- Date / time picker --------------------------------------------------------------

const date = ref("");
const manualDate = ref("");
const manualTime = ref("");
const selectedStartAtIso = ref<string | null>(null);
const showDatePanel = ref(false);
const showTimePanel = ref(false);
const availableDates = ref<string[]>([]);
const availableSlots = ref<Slot[]>([]);
const isDatesLoading = ref(false);
const isSlotsLoading = ref(false);

// Changing duration invalidates whatever date/time was picked, since availability
// depends on it - simplest to just make the tutor re-pick rather than silently reuse a
// slot that might no longer fit.
watch(effectiveDuration, () => {
  date.value = "";
  selectedStartAtIso.value = null;
  showDatePanel.value = false;
  showTimePanel.value = false;
});

async function toggleDatePanel(): Promise<void> {
  showTimePanel.value = false;
  showDatePanel.value = !showDatePanel.value;
  if (!showDatePanel.value) return;
  isDatesLoading.value = true;
  try {
    availableDates.value = await getManualBookingDates(effectiveDuration.value, todayIso(), addDaysIso(todayIso(), 30));
  } finally {
    isDatesLoading.value = false;
  }
}

function pickAvailableDate(pickedDate: string): void {
  date.value = pickedDate;
  selectedStartAtIso.value = null;
  showDatePanel.value = false;
}

function useManualDate(): void {
  if (!manualDate.value) return;
  date.value = manualDate.value;
  selectedStartAtIso.value = null;
  showDatePanel.value = false;
}

async function toggleTimePanel(): Promise<void> {
  if (!date.value) return;
  showDatePanel.value = false;
  showTimePanel.value = !showTimePanel.value;
  if (!showTimePanel.value) return;
  isSlotsLoading.value = true;
  try {
    availableSlots.value = await getManualBookingSlots(effectiveDuration.value, date.value);
  } finally {
    isSlotsLoading.value = false;
  }
}

function pickAvailableSlot(slot: Slot): void {
  if (!slot.available) return;
  selectedStartAtIso.value = slot.start_at;
  showTimePanel.value = false;
}

function useManualTime(): void {
  if (!date.value || !manualTime.value) return;
  selectedStartAtIso.value = mskDateTimeToUtcIso(date.value, manualTime.value);
  showTimePanel.value = false;
}

// --- Booking cards / history ---------------------------------------------------------

const meetingLink = ref("");
const notes = ref("");

const OUTCOME_OPTIONS = [
  { value: "conducted", label: "Проведено успешно" },
  { value: "student_no_show", label: "Ученик не явился" },
  { value: "tutor_no_show", label: "Репетитор не явился" },
];

const STATUS_LABELS: Record<string, string> = {
  cancelled_by_student: "Отменено учеником",
  cancelled_by_tutor: "Отменено репетитором",
  rescheduled: "Перенесено",
};

function isOutcomeEditable(booking: Booking): boolean {
  return booking.status === "scheduled" && !!booking.student_id && new Date(booking.end_at) < new Date();
}

function pastStatusLabel(booking: Booking): string {
  return STATUS_LABELS[booking.status] ?? booking.status;
}

// The tutor cabinet always shows MSK regardless of the tutor's own location
// (project_description.md section 2.3), so "today"/week boundaries for grouping
// use MSK too, not the browser's local timezone.
const MSK = "Europe/Moscow";

const upcoming = computed(() =>
  bookings.value
    .filter((b) => b.status === "scheduled" && !isBeforeToday(b.start_at, MSK))
    .sort((a, b) => a.start_at.localeCompare(b.start_at)),
);
// Расписание и история - два разных взгляда на одни и те же данные, и держать их на
// одной странице значило заставлять пролистывать месяцы вперёд ради вчерашнего
// занятия. Кнопка вверху переключает вид.
const viewMode = ref<"schedule" | "history">("schedule");

// По умолчанию показываем только состоявшиеся: за этим в историю и приходят -
// проставить, что ученик не явился. Отменённые никуда не делись, они за фильтром.
const HISTORY_FILTERS = [
  { value: "conducted", label: "Состоявшиеся" },
  { value: "cancelled", label: "Отменённые и перенесённые" },
  { value: "all", label: "Все" },
] as const;
type HistoryFilter = (typeof HISTORY_FILTERS)[number]["value"];

const historyFilter = ref<HistoryFilter>("conducted");
const historyVisibleCount = ref(30);

function isPast(booking: Booking): boolean {
  return new Date(booking.end_at) < new Date();
}

const historyAll = computed(() =>
  bookings.value
    // Блоки времени без ученика - не занятия, в истории им делать нечего.
    .filter((b) => isPast(b) && !!b.student_id && !b.is_manual_block)
    .filter((b) => {
      if (historyFilter.value === "all") return true;
      const held = b.status === "scheduled" || b.status === "completed";
      return historyFilter.value === "conducted" ? held : !held;
    })
    // Сортировка по дате самого занятия, а не по статусу и не по дате действия:
    // сверху то, что было вчера, а не отмена занятия, которое было бы через месяц.
    .sort((a, b) => b.start_at.localeCompare(a.start_at)),
);
const history = computed(() => historyAll.value.slice(0, historyVisibleCount.value));
const hasMoreHistory = computed(() => historyVisibleCount.value < historyAll.value.length);

function withOccurrences(list: Booking[], occurrences: TutorGroupOccurrence[]): TutorScheduleItem[] {
  return [
    ...list.map((b) => ({ kind: "booking" as const, ...b })),
    ...occurrences.filter((o) => o.status !== "cancelled").map((o) => ({ kind: "occurrence" as const, ...o })),
  ].sort((a, b) => a.start_at.localeCompare(b.start_at));
}

const upcomingOccurrences = computed(() => groupOccurrences.value.filter((o) => !isBeforeToday(o.start_at, MSK)));

const overlapIds = computed(() => {
  const ids = new Set<string>();
  const scheduled = withOccurrences(bookings.value.filter((b) => b.status === "scheduled"), groupOccurrences.value);
  let latestEnd = -Infinity;
  let latestId = "";
  for (const item of scheduled) {
    if (Date.parse(item.start_at) < latestEnd) {
      ids.add(item.id);
      ids.add(latestId);
    }
    const end = Date.parse(item.end_at);
    if (end > latestEnd) {
      latestEnd = end;
      latestId = item.id;
    }
  }
  return ids;
});

const weeks = computed(() =>
  groupByWeekAndDay(withOccurrences(upcoming.value, upcomingOccurrences.value), (item) => item.start_at, MSK),
);

// --- Список карточек или недельная сетка -------------------------------------------

const LAYOUT_STORAGE_KEY = "tutor-bookings-layout";
// Выбор запоминается: кто привык смотреть неделей, не должен переключать каждый раз.
const scheduleLayout = ref<"list" | "week">(
  localStorage.getItem(LAYOUT_STORAGE_KEY) === "week" ? "week" : "list",
);
watch(scheduleLayout, (layout) => localStorage.setItem(LAYOUT_STORAGE_KEY, layout));

// В сетке - вся текущая неделя, включая уже прошедшие дни: это календарь, и пустой
// понедельник в среду выглядел бы как неделя без занятий.
const calendarWeeks = computed(() =>
  groupIntoCalendarWeeks(
    withOccurrences(
      bookings.value.filter((b) => b.status === "scheduled"),
      groupOccurrences.value,
    ),
    (item) => item.start_at,
    MSK,
  ),
);

const studentsById = computed<Record<string, TutorStudent>>(() =>
  Object.fromEntries(students.value.map((s) => [s.id, s])),
);

// Храним id, а не сам объект: после любого действия список перезагружается, и окно
// должно показывать свежие данные. Пропало занятие из расписания (отменили) - окно
// закрывается само.
const openedBookingId = ref<string | null>(null);
const openedBooking = computed(
  () => bookings.value.find((b) => b.id === openedBookingId.value && b.status === "scheduled") ?? null,
);

const openedOccurrenceId = ref<string | null>(null);
const openedOccurrence = computed(
  () => groupOccurrences.value.find((o) => o.id === openedOccurrenceId.value && o.status !== "cancelled") ?? null,
);

function openScheduleItem(item: TutorScheduleItem): void {
  if (item.kind === "occurrence") openedOccurrenceId.value = item.id;
  else openedBookingId.value = item.id;
}

function openedStudentName(booking: Booking): string {
  const student = booking.student_id ? studentsById.value[booking.student_id] : undefined;
  return student ? `${student.last_name} ${student.first_name}`.trim() : (booking.student_display_name ?? "—");
}

function requestRescheduleFromDetails(booking: Booking): void {
  openedBookingId.value = null;
  openReschedule(booking);
}

// The ДЗ badge reflects one aggregate status per student, not per lesson - showing it
// on every upcoming card for a student with a recurring series was misleading (looked
// like each lesson had its own homework). Show it only on that student's earliest
// upcoming card; once that lesson passes without being marked done, it naturally
// drops out of `upcoming` and the badge reappears on the next one instead.
const firstUpcomingBookingIdByStudent = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {};
  for (const booking of upcoming.value) {
    if (booking.student_id && !(booking.student_id in map)) {
      map[booking.student_id] = booking.id;
    }
  }
  return map;
});

function homeworkStatusFor(booking: Booking): "none" | "pending" | "done" {
  if (!booking.student_id) return "none";
  if (firstUpcomingBookingIdByStudent.value[booking.student_id] !== booking.id) return "none";
  return (homeworkStatusByStudent.value[booking.student_id] as "pending" | "done" | undefined) ?? "none";
}

async function load(): Promise<void> {
  const [bookingsData, occurrencesData, homeworkStatusData, studentsData, groupsData, lessonTypesData, boardsData] =
    await Promise.all([
      listTutorBookings(),
      listMyGroupOccurrences(),
      getMyStudentsHomeworkStatus(),
      getMyStudents(),
      listMyGroups(),
      getMyLessonTypes(),
      // Доски грузятся здесь же, а не только после их правки: иначе после
      // перезагрузки страницы карточки оставались бы без ссылок до первого
      // редактирования.
      listMyWhiteboards(),
    ]);
  whiteboards.value = boardsData;
  bookings.value = bookingsData;
  groupOccurrences.value = occurrencesData;
  homeworkStatusByStudent.value = homeworkStatusData;
  students.value = studentsData;
  groups.value = groupsData;
  lessonTypes.value = lessonTypesData;
  if (standardDurations.value.length > 0) {
    durationSelection.value = String(standardDurations.value[0]);
  }
}

function resetForm(): void {
  selectedKey.value = "";
  date.value = "";
  manualDate.value = "";
  manualTime.value = "";
  selectedStartAtIso.value = null;
  showDatePanel.value = false;
  showTimePanel.value = false;
  meetingLink.value = "";
  notes.value = "";
  durationSelection.value = standardDurations.value.length > 0 ? String(standardDurations.value[0]) : CUSTOM_DURATION;
}

// Сервер отвечает 409 на пересечение с уже занятым временем и перечисляет, с чем
// именно. Это не тупик: репетитор один знает, возможно ли занятие внахлёст на самом
// деле (подменил коллегу, разговорный клуб поверх индивидуального), поэтому здесь
// показывается предупреждение с выбором - настоять или вернуться к параметрам.
const overlapWarning = ref("");

async function createBlock(allowOverlap = false): Promise<void> {
  // Сравнение с true, а не приведение к булеву: если обработчик once again позовут
  // из шаблона без скобок, сюда придёт объект события, и он не должен превратиться
  // в согласие на пересечение (и тем более уехать в тело запроса).
  const confirmedOverlap = allowOverlap === true;
  error.value = "";
  if (!confirmedOverlap) overlapWarning.value = "";
  if (selectedKey.value === NEW_STUDENT_KEY) {
    // Иначе запись ушла бы пустым блоком времени: созданного ученика ещё нет.
    error.value = "Сначала создайте ученика или выберите другого в списке";
    return;
  }
  if (!selectedStartAtIso.value) {
    error.value = "Укажите дату и время";
    return;
  }
  const start = new Date(selectedStartAtIso.value);
  const end = new Date(start.getTime() + effectiveDuration.value * 60000);
  try {
    if (selectedEntry.value?.kind === "group") {
      await createOccurrence(selectedEntry.value.id, start.toISOString(), end.toISOString());
    } else {
      await createManualBooking({
        student_id: selectedEntry.value?.kind === "student" ? selectedEntry.value.id : null,
        allow_overlap: confirmedOverlap,
        start_at: start.toISOString(),
        end_at: end.toISOString(),
        meeting_link: meetingLink.value || null,
        notes: notes.value || null,
      });
    }
    resetForm();
    overlapWarning.value = "";
    showForm.value = false;
    await load();
  } catch (err) {
    // 409 у этой ручки бывает единственного рода - пересечение по времени, и сервер
    // перечисляет в тексте, с чем именно. Показываем это как вопрос с выбором,
    // остальные ошибки - как ошибки.
    if (axios.isAxiosError(err) && err.response?.status === 409) {
      overlapWarning.value = apiErrorMessage(err, "Время пересекается с существующей записью");
      return;
    }
    error.value = apiErrorMessage(err, "Не удалось создать запись");
  }
}

// Параметры поменяли - прежнее предупреждение больше не про них, и подтверждать по
// нему нечего.
watch([selectedKey, selectedStartAtIso, effectiveDuration], () => {
  overlapWarning.value = "";
});

function openReschedule(booking: Booking): void {
  reschedulingBooking.value = booking;
}

async function onRescheduled(): Promise<void> {
  reschedulingBooking.value = null;
  await load();
  toast.show("Занятие перенесено");
}

async function onOutcomeChange(booking: Booking, event: Event): Promise<void> {
  const outcome = (event.target as HTMLSelectElement).value;
  await setBookingOutcome(booking.id, outcome);
  await load();
}

onMounted(load);
</script>

<template>
  <div class="flex flex-col gap-6">
    <div>
      <div class="flex flex-wrap items-center gap-2">
        <button
          v-if="viewMode === 'schedule'"
          type="button"
          class="rounded-md border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
          @click="showForm = !showForm"
        >
          {{ showForm ? "Отмена" : "+ Резерв / запись вручную" }}
        </button>
        <button
          type="button"
          class="rounded-md border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
          @click="viewMode = viewMode === 'history' ? 'schedule' : 'history'"
        >
          {{ viewMode === "history" ? "← К расписанию" : "История занятий" }}
        </button>
        <div
          v-if="viewMode === 'schedule'"
          class="ml-auto inline-flex rounded-md border border-slate-300 p-0.5 text-sm dark:border-slate-700"
          role="group"
          aria-label="Вид расписания"
        >
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded px-2.5 py-1"
            :class="scheduleLayout === 'list' ? 'bg-brand-500 text-white' : 'text-slate-500'"
            :aria-pressed="scheduleLayout === 'list'"
            @click="scheduleLayout = 'list'"
          >
            <List class="h-4 w-4" />Список
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded px-2.5 py-1"
            :class="scheduleLayout === 'week' ? 'bg-brand-500 text-white' : 'text-slate-500'"
            :aria-pressed="scheduleLayout === 'week'"
            @click="scheduleLayout = 'week'"
          >
            <CalendarDays class="h-4 w-4" />Неделя
          </button>
        </div>
      </div>
      <form v-if="showForm" class="mt-3 flex max-w-2xl flex-col gap-3 rounded-lg border border-slate-200 p-4 dark:border-slate-800" @submit.prevent="createBlock()">
        <div class="flex flex-wrap items-end gap-2">
          <label class="flex flex-col gap-1 text-sm">
            Ученик / группа
            <select v-model="selectedKey" class="w-64 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700">
              <option value="">&lt;Пусто&gt; (для блока времени)</option>
              <option :value="NEW_STUDENT_KEY">+ Создать нового ученика</option>
              <option v-for="entry in pickerEntries" :key="entry.key" :value="entry.key">{{ entry.label }}</option>
            </select>
          </label>

          <div
            v-if="selectedKey === NEW_STUDENT_KEY"
            class="flex w-full flex-col gap-2 rounded-md border border-slate-200 p-3 dark:border-slate-800"
          >
            <span class="text-sm text-slate-500">
              Ученика без аккаунта можно записывать на занятия и добавлять в группы. Позже он сможет получить доступ к профилю по ссылке с вкладки «Ученики».
            </span>
            <div class="flex flex-wrap gap-2">
              <input v-model="newStudentLastName" placeholder="Фамилия" class="w-40 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-700" />
              <input v-model="newStudentFirstName" placeholder="Имя" class="w-40 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-700" />
              <input v-model="newStudentPatronymic" placeholder="Отчество" class="w-40 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-700" />
              <select v-model.number="newStudentGrade" class="w-32 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-700">
                <option :value="null">Класс —</option>
                <option v-for="n in 11" :key="n" :value="n">{{ n }}-й класс</option>
              </select>
            </div>
            <button
              type="button"
              :disabled="isCreatingStudent || !newStudentFirstName.trim() || !newStudentLastName.trim()"
              class="w-fit rounded-md bg-brand-500 px-3 py-1.5 text-sm text-white disabled:opacity-50"
              @click="createStudentInline"
            >
              Создать и выбрать
            </button>
          </div>

          <label class="flex flex-col gap-1 text-sm">
            Длительность
            <div class="flex gap-2">
              <select v-model="durationSelection" class="w-40 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700">
                <option v-for="d in standardDurations" :key="d" :value="String(d)">{{ d }} мин</option>
                <option :value="CUSTOM_DURATION">Другое (вручную)</option>
              </select>
              <input
                v-if="durationSelection === CUSTOM_DURATION"
                v-model.number="customDurationMinutes"
                type="number"
                min="1"
                class="w-24 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700"
              />
            </div>
          </label>
        </div>

        <div class="flex flex-wrap items-start gap-2">
          <div class="flex flex-col gap-1 text-sm">
            Дата
            <button
              type="button"
              class="w-48 rounded-md border border-slate-300 px-2 py-1.5 text-left dark:border-slate-700"
              @click="toggleDatePanel"
            >
              {{ date ? formatDate(date + "T00:00:00Z") : "Выбрать дату…" }}
            </button>
            <div v-if="showDatePanel" class="w-72 rounded-md border border-slate-200 p-3 dark:border-slate-800">
              <p v-if="isDatesLoading" class="text-xs text-slate-400">Загрузка дат…</p>
              <p v-else-if="availableDates.length === 0" class="text-xs text-slate-400">Нет свободных дат в ближайший месяц.</p>
              <div v-else class="flex max-h-48 flex-wrap gap-1.5 overflow-y-auto">
                <button
                  v-for="d in availableDates"
                  :key="d"
                  type="button"
                  class="rounded-md border border-slate-300 px-2 py-1 text-xs hover:border-brand-400 dark:border-slate-700"
                  @click="pickAvailableDate(d)"
                >
                  {{ formatDate(d + "T00:00:00Z") }}
                </button>
              </div>
              <div class="mt-3 flex items-end gap-2 border-t border-slate-200 pt-3 dark:border-slate-800">
                <label class="flex flex-col gap-1 text-xs">
                  Другая дата
                  <input v-model="manualDate" type="date" class="rounded-md border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" />
                </label>
                <button type="button" class="rounded-md border border-slate-300 px-2 py-1 text-xs dark:border-slate-700" @click="useManualDate">
                  Выбрать
                </button>
              </div>
            </div>
          </div>

          <div class="flex flex-col gap-1 text-sm">
            Время
            <button
              type="button"
              class="w-48 rounded-md border border-slate-300 px-2 py-1.5 text-left disabled:opacity-40 dark:border-slate-700"
              :disabled="!date"
              @click="toggleTimePanel"
            >
              {{ selectedStartAtIso ? `${formatMskTime(selectedStartAtIso)} (МСК)` : "Выбрать время…" }}
            </button>
            <div v-if="showTimePanel" class="w-72 rounded-md border border-slate-200 p-3 dark:border-slate-800">
              <p v-if="isSlotsLoading" class="text-xs text-slate-400">Загрузка времени…</p>
              <div v-else class="grid max-h-48 grid-cols-3 gap-1.5 overflow-y-auto">
                <button
                  v-for="slot in availableSlots"
                  :key="slot.start_at"
                  type="button"
                  :disabled="!slot.available"
                  class="rounded-md border px-2 py-1 text-xs disabled:cursor-not-allowed disabled:opacity-30"
                  :class="
                    slot.available
                      ? 'border-slate-300 hover:border-brand-400 dark:border-slate-700'
                      : 'border-slate-200 dark:border-slate-800'
                  "
                  @click="pickAvailableSlot(slot)"
                >
                  {{ formatTime(slot.start_at) }}
                </button>
              </div>
              <div class="mt-3 flex items-end gap-2 border-t border-slate-200 pt-3 dark:border-slate-800">
                <label class="flex flex-col gap-1 text-xs">
                  Другое время (МСК)
                  <input v-model="manualTime" type="time" class="rounded-md border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" />
                </label>
                <button type="button" class="rounded-md border border-slate-300 px-2 py-1 text-xs dark:border-slate-700" @click="useManualTime">
                  Выбрать
                </button>
              </div>
            </div>
          </div>
        </div>

        <div v-if="!isGroupSelected" class="flex flex-wrap items-end gap-2">
          <label class="flex flex-col gap-1 text-sm">
            Ссылка на занятие
            <input v-model="meetingLink" class="w-48 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            Примечание
            <input
              v-model="notes"
              maxlength="2000"
              placeholder="видно только вам"
              class="w-48 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700"
            />
          </label>
        </div>

        <div
          v-if="overlapWarning"
          class="flex flex-col gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200"
        >
          <span>{{ overlapWarning }}</span>
          <span class="text-xs">
            Занятие можно поставить и так — например, если вы ведёте его вместе с коллегой или знаете,
            что участники не пересекутся. Проверьте параметры, если это не то, чего вы хотели.
          </span>
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              class="rounded-md bg-brand-500 px-3 py-1.5 text-sm text-white"
              @click="createBlock(true)"
            >
              Всё равно создать
            </button>
            <button
              type="button"
              class="rounded-md border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
              @click="overlapWarning = ''"
            >
              Изменить параметры
            </button>
          </div>
        </div>

        <button
          v-if="!overlapWarning"
          type="submit"
          class="self-start rounded-md bg-brand-500 px-3 py-1.5 text-sm text-white"
        >
          Создать
        </button>
      </form>
      <p v-if="error" class="mt-2 max-w-2xl text-sm text-red-600 dark:text-red-400">{{ error }}</p>
    </div>

    <section v-if="viewMode === 'schedule' && scheduleLayout === 'week'">
      <BookingsWeekGrid :weeks="calendarWeeks" :students="studentsById" :overlap-ids="overlapIds" @open="openScheduleItem" />
    </section>

    <section v-else-if="viewMode === 'schedule'" class="max-w-2xl">
      <BookingScheduleGroups :weeks="weeks">
        <template #default="{ item }">
          <div :class="overlapIds.has(item.id) ? 'rounded-lg bg-amber-100 p-1 ring-2 ring-amber-500 dark:bg-amber-950' : undefined">
            <p v-if="overlapIds.has(item.id)" class="px-2 py-1 text-xs font-semibold text-amber-900 dark:text-amber-200">Накладка</p>
            <TutorGroupOccurrenceCard v-if="item.kind === 'occurrence'" :occurrence="item" @changed="load" />
            <BookingCard
              v-else
              :booking="item"
              role="tutor"
              :homework-status="homeworkStatusFor(item)"
              :whiteboards="boardsForStudent(item.student_id)"
              @changed="load"
              @boards-changed="loadWhiteboards"
              @reschedule-requested="openReschedule"
            />
          </div>
        </template>
      </BookingScheduleGroups>
    </section>

    <section v-else class="max-w-2xl">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-lg font-medium">История занятий</h2>
        <div class="flex flex-wrap gap-1">
          <button
            v-for="option in HISTORY_FILTERS"
            :key="option.value"
            type="button"
            class="rounded-md border px-2.5 py-1 text-xs transition-colors"
            :class="
              historyFilter === option.value
                ? 'border-brand-500 bg-brand-50 font-medium text-brand-800 dark:bg-brand-900/40 dark:text-brand-200'
                : 'border-slate-300 text-slate-600 hover:border-brand-400 dark:border-slate-700 dark:text-slate-300'
            "
            @click="historyFilter = option.value"
          >
            {{ option.label }}
          </button>
        </div>
      </div>

      <p v-if="history.length === 0" class="mt-3 text-sm text-slate-400">
        Прошедших занятий нет.
      </p>

      <div
        v-for="booking in history"
        :key="booking.id"
        class="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-200 px-3 py-2 text-sm dark:border-slate-800"
      >
        <div class="flex flex-col">
          <span>{{ formatDateTimeWithMsk(booking.start_at) }}</span>
          <span class="text-xs text-slate-500">
            {{ booking.student_display_name ?? "—" }}
            <template v-if="booking.lesson_type_name"> · {{ booking.lesson_type_name }}</template>
          </span>
        </div>
        <select
          v-if="isOutcomeEditable(booking)"
          :value="booking.outcome ?? 'conducted'"
          class="rounded-md border border-slate-300 bg-transparent px-2 py-1 text-xs dark:border-slate-700"
          @change="onOutcomeChange(booking, $event)"
        >
          <option v-for="opt in OUTCOME_OPTIONS" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
        </select>
        <div v-else class="text-xs text-slate-500">{{ pastStatusLabel(booking) }}</div>
      </div>

      <button
        v-if="hasMoreHistory"
        type="button"
        class="mt-3 text-xs text-slate-500 underline"
        @click="historyVisibleCount += 30"
      >
        Показать ещё
      </button>
    </section>

    <BookingDetailsModal
      v-if="openedBooking"
      :booking="openedBooking"
      :student-name="openedStudentName(openedBooking)"
      :student-grade="openedBooking.student_id ? (studentsById[openedBooking.student_id]?.grade ?? null) : null"
      :homework-status="
        openedBooking.student_id
          ? ((homeworkStatusByStudent[openedBooking.student_id] as 'pending' | 'done' | undefined) ?? 'none')
          : 'none'
      "
      :whiteboards="boardsForStudent(openedBooking.student_id)"
      @close="openedBookingId = null"
      @changed="load"
      @boards-changed="loadWhiteboards"
      @reschedule-requested="requestRescheduleFromDetails"
    />

    <GroupOccurrenceDetailsModal
      v-if="openedOccurrence"
      :occurrence="openedOccurrence"
      :whiteboards="boardsForGroup(openedOccurrence.group_id)"
      @close="openedOccurrenceId = null"
      @changed="load"
      @boards-changed="loadWhiteboards"
    />

    <RescheduleModal
      v-if="reschedulingBooking"
      :booking="reschedulingBooking"
      @close="reschedulingBooking = null"
      @rescheduled="onRescheduled"
    />
  </div>
</template>
