<script setup lang="ts">
import axios from "axios";
import {
  AlertTriangle,
  BookOpen,
  CalendarClock,
  KeyRound,
  Link2,
  Pencil,
  Plus,
  Repeat,
  Search,
  StickyNote,
  Trash2,
  Video,
} from "lucide-vue-next";
import { DialogContent, DialogDescription, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from "reka-ui";
import { computed, onMounted, ref } from "vue";

import {
  createManualBooking,
  listTutorRecurringSeries,
  stopSeries,
  type TutorRecurringSeries,
} from "@/api/bookings";
import {
  createClaimLink,
  createManagedStudent,
  deleteManagedStudent,
  getMyStudentsWithStats,
  setStudentMeetingLink,
  setStudentNote,
  updateManagedStudent,
  type TutorStudentStats,
} from "@/api/tutors";
import { getMyLessonTypes } from "@/api/tutors";
import { listMyWhiteboards, type Whiteboard } from "@/api/whiteboards";
import UserAvatar from "@/components/UserAvatar.vue";
import WhiteboardBlock from "@/components/WhiteboardBlock.vue";
import WhiteboardsModal from "@/components/WhiteboardsModal.vue";
import type { LessonType } from "@/types/tutor";
import { apiErrorMessage } from "@/utils/apiError";
import { formatDateTimeWithMsk, mskDateTimeToUtcIso, nextMskDateForWeekday } from "@/utils/time";

// Кнопки действий в шапке карточки.
const ACTION =
  "inline-flex items-center gap-1.5 rounded-md border border-slate-300 px-2.5 py-1 text-slate-600 transition-colors hover:border-brand-400 dark:border-slate-700 dark:text-slate-300";

const emit = defineEmits<{ created: [student: TutorStudentStats] }>();

const students = ref<TutorStudentStats[]>([]);
const isLoading = ref(true);
const error = ref("");

// Доски привязаны к паре репетитор-ученик, поэтому грузятся списком на всю страницу
// и раскладываются по карточкам здесь же.
const whiteboards = ref<Whiteboard[]>([]);
const boardsModalStudentId = ref<string | null>(null);

function boardsFor(studentId: string): Whiteboard[] {
  return whiteboards.value.filter((board) => board.student_id === studentId);
}

async function loadWhiteboards(): Promise<void> {
  whiteboards.value = await listMyWhiteboards();
}

// --- Постоянная ссылка на занятие ---------------------------------------------------

// Правится прямо в строке ученика: репетитор смотрит на список, видит, что ссылка
// устарела, и меняет её здесь же, а не через карточку какого-нибудь занятия.
const editingLinkId = ref<string | null>(null);
const linkDraft = ref("");

function startEditLink(student: TutorStudentStats): void {
  editingLinkId.value = student.id;
  linkDraft.value = student.meeting_link ?? "";
  error.value = "";
}

async function saveLink(student: TutorStudentStats): Promise<void> {
  error.value = "";
  try {
    await setStudentMeetingLink(student.id, linkDraft.value.trim() || null);
    editingLinkId.value = null;
    await load();
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось сохранить ссылку");
  }
}

// --- Сортировка --------------------------------------------------------------------

const SORTS = [
  { value: "activity", label: "По занятиям (ближайшие сверху)" },
  { value: "name", label: "По ФИО" },
  { value: "lessons", label: "По числу занятий" },
  { value: "last", label: "По последнему занятию" },
] as const;
type SortKey = (typeof SORTS)[number]["value"];

const sortKey = ref<SortKey>("activity");

function time(value: string | null): number {
  return value ? new Date(value).getTime() : 0;
}

const sortedStudents = computed(() => {
  const rows = [...students.value];
  switch (sortKey.value) {
    case "name":
      return rows.sort((a, b) => fullName(a).localeCompare(fullName(b), "ru"));
    case "lessons":
      return rows.sort((a, b) => b.lessons_held - a.lessons_held || fullName(a).localeCompare(fullName(b), "ru"));
    case "last":
      // Те, с кем занимались недавно, сверху; никогда не занимавшиеся - в конце.
      return rows.sort((a, b) => time(b.last_lesson_at) - time(a.last_lesson_at));
    default:
      // Порядок с сервера: сначала с ближайшим занятием, потом по последнему
      // прошедшему, в конце заведённые вручную без записей.
      return rows;
  }
});

// --- Поиск ---------------------------------------------------------------------------

const query = ref("");

/** Регистр и «ё» не должны мешать найти «Алёну» по «алена». */
function fold(value: string): string {
  return value.toLocaleLowerCase("ru").replace(/ё/g, "е");
}

const visibleStudents = computed(() => {
  const terms = fold(query.value).split(/\s+/).filter(Boolean);
  if (terms.length === 0) return sortedStudents.value;
  return sortedStudents.value.filter((student) => {
    const name = fold(fullName(student));
    return terms.every((term) => name.includes(term));
  });
});

// Форма заведения ученика вручную. Почты и пароля здесь нет намеренно: их задаёт сам
// ученик, если однажды заберёт профиль по ссылке-приглашению.
const showForm = ref(false);
const editingId = ref<string | null>(null);
const firstName = ref("");
const lastName = ref("");
const patronymic = ref("");
const grade = ref<number | null>(null);
const isSaving = ref(false);

// Примечание правится по месту, у каждой строки своё состояние.
const noteDrafts = ref<Record<string, string>>({});
const openNoteId = ref<string | null>(null);
const claimLinks = ref<Record<string, string>>({});
const copiedId = ref<string | null>(null);

// --- Еженедельные занятия ---------------------------------------------------------

const WEEKDAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];

const series = ref<TutorRecurringSeries[]>([]);
const lessonTypes = ref<LessonType[]>([]);
const openSeriesStudentId = ref<string | null>(null);
const seriesWeekday = ref(0);
const seriesTime = ref("18:00");
const seriesLessonTypeId = ref("");
const isSavingSeries = ref(false);

/** «2026-11-25» -> «ср, 25 ноября» - дата пропущенной недели серии. */
function formatSkipDate(date: string): string {
  const [year, month, day] = date.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString("ru-RU", {
    day: "numeric",
    month: "long",
    weekday: "short",
    timeZone: "UTC",
  });
}

function seriesFor(studentId: string): TutorRecurringSeries[] {
  return series.value.filter((row) => row.student_id === studentId);
}

async function openSeriesForm(student: TutorStudentStats): Promise<void> {
  error.value = "";
  openSeriesStudentId.value = openSeriesStudentId.value === student.id ? null : student.id;
  if (openSeriesStudentId.value === null) return;
  if (lessonTypes.value.length === 0) {
    lessonTypes.value = (await getMyLessonTypes()).filter((t) => t.format === "individual");
  }
  seriesLessonTypeId.value = lessonTypes.value[0]?.id ?? "";
}

const seriesOverlap = ref<{ payload: Parameters<typeof createManualBooking>[0]; conflicts: string[] } | null>(null);

async function createSeries(student: TutorStudentStats): Promise<void> {
  const lessonType = lessonTypes.value.find((t) => t.id === seriesLessonTypeId.value);
  if (!lessonType) {
    error.value = "Сначала добавьте тип индивидуального занятия во вкладке «Расписание»";
    return;
  }
  const start = mskDateTimeToUtcIso(nextMskDateForWeekday(seriesWeekday.value, seriesTime.value), seriesTime.value);
  const end = new Date(Date.parse(start) + lessonType.duration_minutes * 60000).toISOString();
  await saveSeries({
    student_id: student.id,
    lesson_type_id: lessonType.id,
    start_at: start,
    end_at: end,
    repeat_weekly: true,
    allow_overlap: false,
  });
}

async function saveSeries(payload: Parameters<typeof createManualBooking>[0]): Promise<void> {
  seriesOverlap.value = null;
  error.value = "";
  isSavingSeries.value = true;
  try {
    const booking = await createManualBooking(payload);
    // Первое занятие встало, а на следующих неделях время занято другими - повтора
    // нет, и молча показать «готово» было бы неправдой.
    if (booking.recurring_created === 0) {
      error.value =
        "Еженедельные занятия не назначены: на следующих неделях это время занято. Назначено только одно занятие - выберите другое время для повтора.";
    }
    openSeriesStudentId.value = null;
    await load();
  } catch (err) {
    const detail = axios.isAxiosError(err) && err.response?.status === 409 ? err.response.data?.detail : null;
    if (detail?.code === "series_overlap" && Array.isArray(detail.conflicts)) {
      seriesOverlap.value = { payload, conflicts: detail.conflicts };
    } else {
      error.value = apiErrorMessage(err, "Не удалось назначить занятие");
    }
  } finally {
    isSavingSeries.value = false;
  }
}

async function stopOneSeries(row: TutorRecurringSeries): Promise<void> {
  const when = `${WEEKDAYS[row.weekday].toLowerCase()} в ${row.start_time.slice(0, 5)}`;
  if (
    !window.confirm(
      `Остановить еженедельные занятия (${when})? Уже созданные занятия останутся в расписании.`,
    )
  ) {
    return;
  }
  error.value = "";
  try {
    await stopSeries(row.id);
    await load();
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось остановить серию");
  }
}

async function load(): Promise<void> {
  isLoading.value = true;
  try {
    [students.value, series.value, whiteboards.value] = await Promise.all([
      getMyStudentsWithStats(),
      listTutorRecurringSeries(),
      listMyWhiteboards(),
    ]);
  } finally {
    isLoading.value = false;
  }
}

function fullName(student: TutorStudentStats): string {
  return [student.last_name, student.first_name, student.patronymic].filter(Boolean).join(" ");
}

function startCreate(): void {
  editingId.value = null;
  firstName.value = "";
  lastName.value = "";
  patronymic.value = "";
  grade.value = null;
  showForm.value = true;
}

function startEdit(student: TutorStudentStats): void {
  editingId.value = student.id;
  firstName.value = student.first_name;
  lastName.value = student.last_name;
  patronymic.value = student.patronymic ?? "";
  grade.value = student.grade;
  showForm.value = true;
}

async function save(): Promise<void> {
  error.value = "";
  isSaving.value = true;
  try {
    const payload = {
      first_name: firstName.value.trim(),
      last_name: lastName.value.trim(),
      patronymic: patronymic.value.trim() || null,
      grade: grade.value,
    };
    if (editingId.value) {
      await updateManagedStudent(editingId.value, payload);
    } else {
      const created = await createManagedStudent(payload);
      // Форма записи вручную открыта на той же странице кабинета - пусть сразу
      // увидит нового ученика в своём списке.
      emit("created", created);
    }
    showForm.value = false;
    await load();
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось сохранить ученика");
  } finally {
    isSaving.value = false;
  }
}

async function remove(student: TutorStudentStats): Promise<void> {
  if (
    !window.confirm(
      `Удалить ученика «${fullName(student)}»? Его занятия останутся в расписании как ` +
        "свободные блоки времени, домашние задания и участие в группах будут удалены.",
    )
  ) {
    return;
  }
  error.value = "";
  try {
    await deleteManagedStudent(student.id);
    await load();
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось удалить ученика");
  }
}

function toggleNote(student: TutorStudentStats): void {
  openNoteId.value = openNoteId.value === student.id ? null : student.id;
  noteDrafts.value = { ...noteDrafts.value, [student.id]: student.note ?? "" };
}

async function saveNote(student: TutorStudentStats): Promise<void> {
  error.value = "";
  try {
    await setStudentNote(student.id, noteDrafts.value[student.id] ?? "");
    openNoteId.value = null;
    await load();
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось сохранить примечание");
  }
}

async function makeClaimLink(student: TutorStudentStats): Promise<void> {
  error.value = "";
  try {
    const link = await createClaimLink(student.id);
    claimLinks.value = { ...claimLinks.value, [student.id]: link.url };
    try {
      await navigator.clipboard.writeText(link.url);
      copiedId.value = student.id;
      window.setTimeout(() => (copiedId.value = null), 2000);
    } catch {
      // Буфер может быть недоступен (нет https, отказ в правах) - ссылка всё равно
      // показана рядом, её можно скопировать руками.
    }
  } catch (err) {
    error.value = apiErrorMessage(err, "Не удалось создать ссылку");
  }
}

defineExpose({ reload: load });
onMounted(load);
</script>

<template>
  <section>
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="text-xl font-semibold">Ученики</h2>
      <div class="flex flex-wrap items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            v-model="query"
            type="search"
            placeholder="Поиск по имени"
            aria-label="Поиск ученика по имени"
            class="w-56 rounded-md border border-slate-300 bg-transparent py-1.5 pr-2 pl-8 text-sm dark:border-slate-700"
          />
        </div>
        <select
          v-model="sortKey"
          aria-label="Сортировка"
          class="rounded-md border border-slate-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-700"
        >
          <option v-for="option in SORTS" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
        <button
          type="button"
          class="rounded-md border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
          @click="showForm ? (showForm = false) : startCreate()"
        >
          {{ showForm ? "Отмена" : "+ Новый ученик" }}
        </button>
      </div>
    </div>

    <form
      v-if="showForm"
      class="mt-3 flex flex-col gap-3 rounded-lg border border-slate-200 p-4 dark:border-slate-800"
      @submit.prevent="save"
    >
      <p class="text-sm text-slate-500">
        {{
          editingId
            ? "Данные ученика видны только вам."
            : "Ученик без аккаунта: вы сможете записывать его на занятия и добавлять в группы. Позже он сможет забрать профиль себе по ссылке."
        }}
      </p>
      <div class="flex flex-wrap gap-2">
        <label class="flex flex-col gap-1 text-sm">
          Фамилия
          <input v-model="lastName" required class="w-44 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700" />
        </label>
        <label class="flex flex-col gap-1 text-sm">
          Имя
          <input v-model="firstName" required class="w-44 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700" />
        </label>
        <label class="flex flex-col gap-1 text-sm">
          Отчество
          <input v-model="patronymic" class="w-44 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700" />
        </label>
        <label class="flex flex-col gap-1 text-sm">
          Класс
          <select v-model.number="grade" class="w-32 rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700">
            <option :value="null">—</option>
            <option v-for="n in 11" :key="n" :value="n">{{ n }}-й класс</option>
          </select>
        </label>
      </div>
      <button type="submit" :disabled="isSaving" class="w-fit rounded-md bg-brand-500 px-3 py-1.5 text-sm text-white disabled:opacity-50">
        {{ editingId ? "Сохранить" : "Создать ученика" }}
      </button>
    </form>

    <p v-if="error" class="mt-3 text-sm text-red-600 dark:text-red-400">{{ error }}</p>
    <p v-if="isLoading" class="mt-3 text-sm text-slate-400">Загрузка…</p>
    <p v-else-if="students.length === 0" class="mt-3 text-sm text-slate-400">
      Учеников пока нет. Они появятся здесь после первой записи — или заведите ученика вручную.
    </p>

    <p v-else-if="visibleStudents.length === 0" class="mt-3 text-sm text-slate-400">
      Никого не нашлось по запросу «{{ query.trim() }}».
    </p>

    <div v-else class="mt-4 flex flex-col gap-4">
      <article
        v-for="student in visibleStudents"
        :key="student.id"
        data-student-card
        class="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900"
      >
        <!-- Шапка: кто это и что с ним можно сделать. -->
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="flex items-center gap-4">
            <UserAvatar :photo-url="student.photo_url" :name="student.first_name" size="lg" />
            <div class="flex flex-col gap-1">
              <RouterLink :to="`/students/${student.id}`" class="text-lg font-semibold hover:underline">
                {{ fullName(student) }}
              </RouterLink>
              <div class="flex flex-wrap items-center gap-1.5 text-sm">
                <span
                  v-if="student.grade"
                  class="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300"
                >
                  {{ student.grade }}-й класс
                </span>
                <span
                  v-if="student.is_managed"
                  class="rounded-full bg-amber-50 px-2.5 py-0.5 text-amber-800 dark:bg-amber-900/30 dark:text-amber-200"
                  title="Профиль заведён вами: ученик пока не может войти на сайт"
                >
                  без аккаунта
                </span>
              </div>
            </div>
          </div>
          <div class="flex flex-wrap gap-1.5 text-sm">
            <button type="button" :class="ACTION" @click="toggleNote(student)">
              <StickyNote class="h-4 w-4" />{{ student.note ? "Примечание" : "+ Примечание" }}
            </button>
            <template v-if="student.is_managed">
              <button type="button" :class="ACTION" @click="startEdit(student)">
                <Pencil class="h-4 w-4" />Изменить
              </button>
              <button type="button" :class="ACTION" @click="makeClaimLink(student)">
                <KeyRound class="h-4 w-4" />{{ copiedId === student.id ? "Ссылка скопирована" : "Ссылка для входа" }}
              </button>
              <button
                type="button"
                :class="[ACTION, 'text-red-600 hover:border-red-300 dark:text-red-400']"
                title="Удалить ученика"
                aria-label="Удалить ученика"
                @click="remove(student)"
              >
                <Trash2 class="h-4 w-4" />
              </button>
            </template>
          </div>
        </div>

        <!-- Примечание - сразу под именем: это то, что репетитор хотел себе напомнить. -->
        <p
          v-if="student.note && openNoteId !== student.id"
          class="mt-4 rounded-lg bg-amber-50 px-4 py-3 whitespace-pre-wrap text-slate-700 dark:bg-amber-900/20 dark:text-slate-200"
        >
          {{ student.note }}
        </p>
        <div v-if="openNoteId === student.id" class="mt-4 flex flex-col gap-2">
          <textarea
            v-model="noteDrafts[student.id]"
            rows="3"
            maxlength="2000"
            placeholder="Например: повторить системы счисления на следующем занятии"
            class="w-full rounded-md border border-slate-300 bg-transparent px-3 py-2 dark:border-slate-700"
          ></textarea>
          <div class="flex items-center gap-2">
            <button type="button" class="rounded-md bg-brand-500 px-3 py-1.5 text-sm text-white" @click="saveNote(student)">
              Сохранить
            </button>
            <span class="text-sm text-slate-400">Видно только вам. Пустое поле удалит примечание.</span>
          </div>
        </div>

        <div v-if="claimLinks[student.id]" class="mt-4 flex flex-col gap-1">
          <span class="text-sm text-slate-500">
            Отправьте ссылку ученику — по ней он задаст себе вход и получит этот профиль вместе со всеми занятиями. Ссылка действует 30 дней.
          </span>
          <input
            :value="claimLinks[student.id]"
            readonly
            class="w-full rounded-md border border-slate-300 bg-slate-50 px-3 py-1.5 text-sm text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
          />
        </div>

        <!-- Занятие и доска - то, что открывают перед каждым уроком; оформлены так же,
             как в карточке занятия недельного расписания. -->
        <div class="mt-4 grid gap-3 md:grid-cols-2">
          <div class="flex min-w-0 flex-col gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
            <span class="text-xs font-medium tracking-wide text-slate-400 uppercase">Постоянная ссылка на занятие</span>
            <template v-if="editingLinkId === student.id">
              <input
                v-model="linkDraft"
                type="url"
                placeholder="https://…"
                class="w-full rounded-md border border-slate-300 bg-transparent px-3 py-1.5 text-sm dark:border-slate-700"
                @keydown.enter.prevent="saveLink(student)"
              />
              <div class="flex items-center gap-2 text-sm">
                <button type="button" class="rounded-md bg-brand-500 px-3 py-1.5 text-white" @click="saveLink(student)">
                  Сохранить
                </button>
                <button type="button" class="text-slate-500 underline" @click="editingLinkId = null">Отмена</button>
              </div>
              <span class="text-xs text-slate-400">
                Ссылка проставится во все запланированные занятия с этим учеником и во все новые. Пустое поле уберёт её.
              </span>
            </template>
            <template v-else-if="student.meeting_link">
              <a
                :href="student.meeting_link"
                target="_blank"
                rel="noopener noreferrer"
                data-meeting-link
                class="inline-flex items-center justify-center gap-2 rounded-lg bg-brand-500 px-4 py-2.5 font-medium text-white transition-colors hover:bg-brand-600"
              >
                <Video class="h-5 w-5" />Перейти на занятие
              </a>
              <div class="flex min-w-0 items-center gap-2 text-sm">
                <span class="truncate text-slate-500" :title="student.meeting_link">{{ student.meeting_link }}</span>
                <button
                  type="button"
                  class="inline-flex shrink-0 items-center gap-1 text-slate-500 underline"
                  @click="startEditLink(student)"
                >
                  <Link2 class="h-3.5 w-3.5" />изменить
                </button>
              </div>
            </template>
            <button
              v-else
              type="button"
              class="inline-flex items-center justify-center gap-2 rounded-lg border border-dashed border-brand-400 px-4 py-2.5 font-medium text-brand-700 transition-colors hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/30"
              @click="startEditLink(student)"
            >
              <Video class="h-5 w-5" />Указать ссылку на занятие
            </button>
          </div>

          <WhiteboardBlock :boards="boardsFor(student.id)" can-manage @manage="boardsModalStudentId = student.id" />
        </div>

        <!-- Цифры по ученику - плитками, чтобы читались с одного взгляда. -->
        <div class="mt-4 grid grid-cols-2 gap-3 lg:grid-cols-4" data-student-stats>
          <div class="rounded-lg bg-slate-50 px-3 py-2.5 dark:bg-slate-800/60">
            <div class="text-xs text-slate-500 dark:text-slate-400">Проведено занятий</div>
            <div class="text-2xl font-semibold">{{ student.lessons_held }}</div>
          </div>
          <div
            class="rounded-lg px-3 py-2.5"
            :class="student.no_shows > 0 ? 'bg-red-50 dark:bg-red-900/20' : 'bg-slate-50 dark:bg-slate-800/60'"
          >
            <div class="text-xs text-slate-500 dark:text-slate-400">Пропусков</div>
            <div class="text-2xl font-semibold" :class="{ 'text-red-700 dark:text-red-300': student.no_shows > 0 }">
              {{ student.no_shows }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-50 px-3 py-2.5 dark:bg-slate-800/60">
            <div class="flex items-center gap-1 text-xs text-slate-500 dark:text-slate-400">
              <BookOpen class="h-3.5 w-3.5" />Домашние задания
            </div>
            <div v-if="student.homework_done + student.homework_pending > 0" class="flex flex-wrap items-baseline gap-x-2">
              <span class="text-2xl font-semibold">{{ student.homework_done }}</span>
              <span class="text-sm text-slate-500">сдано</span>
              <span v-if="student.homework_pending > 0" class="text-sm text-amber-700 dark:text-amber-300">
                · {{ student.homework_pending }} не сдано
              </span>
            </div>
            <div v-else class="text-2xl text-slate-300 dark:text-slate-600">—</div>
          </div>
          <div class="rounded-lg bg-slate-50 px-3 py-2.5 dark:bg-slate-800/60">
            <div class="flex items-center gap-1 text-xs text-slate-500 dark:text-slate-400">
              <CalendarClock class="h-3.5 w-3.5" />{{ student.next_lesson_at ? "Ближайшее занятие" : "Последнее занятие" }}
            </div>
            <div v-if="student.next_lesson_at ?? student.last_lesson_at" class="mt-1 font-medium">
              {{ formatDateTimeWithMsk((student.next_lesson_at ?? student.last_lesson_at)!) }}
            </div>
            <div v-else class="text-2xl text-slate-300 dark:text-slate-600">—</div>
          </div>
        </div>

        <!-- Еженедельные занятия: каждая серия - своей плашкой, пропуски под ней. -->
        <div class="mt-4">
          <div class="flex items-center justify-between gap-2">
            <span class="text-xs font-medium tracking-wide text-slate-400 uppercase">Еженедельные занятия</span>
            <button
              type="button"
              class="inline-flex items-center gap-1 text-sm text-brand-700 hover:underline dark:text-brand-300"
              @click="openSeriesForm(student)"
            >
              <template v-if="openSeriesStudentId === student.id">Отмена</template>
              <template v-else><Plus class="h-4 w-4" />Еженедельное занятие</template>
            </button>
          </div>

          <p
            v-if="seriesFor(student.id).length === 0 && openSeriesStudentId !== student.id"
            class="mt-1 text-sm text-slate-400"
          >
            Нет — занятия назначаются по одному.
          </p>

          <div v-if="seriesFor(student.id).length > 0" class="mt-2 flex flex-col gap-2">
            <div
              v-for="row in seriesFor(student.id)"
              :key="row.id"
              data-series
              class="rounded-lg border px-4 py-3"
              :class="
                row.skipped_weeks.length > 0
                  ? 'border-amber-300 bg-amber-50/60 dark:border-amber-800 dark:bg-amber-900/10'
                  : 'border-brand-200 bg-brand-50/50 dark:border-brand-900 dark:bg-brand-900/10'
              "
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-3">
                  <span class="rounded-full bg-white p-2 text-brand-600 shadow-sm dark:bg-slate-800 dark:text-brand-300">
                    <Repeat class="h-4 w-4" />
                  </span>
                  <div>
                    <div class="font-medium">
                      {{ WEEKDAYS[row.weekday] }}, {{ row.start_time.slice(0, 5) }}
                      <span class="font-normal text-slate-500">МСК</span>
                    </div>
                    <div class="text-sm text-slate-500">{{ row.lesson_type_name }}</div>
                  </div>
                </div>
                <button
                  type="button"
                  class="rounded-md border border-slate-300 bg-white px-3 py-1 text-sm text-slate-600 transition-colors hover:border-red-300 hover:text-red-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
                  @click="stopOneSeries(row)"
                >
                  Остановить
                </button>
              </div>
              <div
                v-if="row.skipped_weeks.length > 0"
                data-series-conflicts
                class="mt-3 flex flex-col gap-1 border-t border-amber-200 pt-2 text-sm dark:border-amber-800"
              >
                <span class="inline-flex items-center gap-1 font-medium text-amber-800 dark:text-amber-200">
                  <AlertTriangle class="h-4 w-4" />Недели без занятия — время занято:
                </span>
                <span v-for="week in row.skipped_weeks" :key="week.date" class="text-slate-700 dark:text-slate-300">
                  {{ formatSkipDate(week.date) }} — {{ week.conflicts.join("; ") }}
                </span>
              </div>
            </div>
          </div>

          <div
            v-if="openSeriesStudentId === student.id"
            class="mt-2 flex flex-col gap-2 rounded-lg border border-slate-200 p-4 dark:border-slate-800"
          >
            <div class="flex flex-wrap items-end gap-2">
              <label class="flex flex-col gap-1 text-sm">
                День недели
                <select v-model.number="seriesWeekday" class="rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700">
                  <option v-for="(day, index) in WEEKDAYS" :key="index" :value="index">{{ day }}</option>
                </select>
              </label>
              <label class="flex flex-col gap-1 text-sm">
                Время (МСК)
                <input v-model="seriesTime" type="time" class="rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700" />
              </label>
              <label class="flex flex-col gap-1 text-sm">
                Тип занятия
                <select v-model="seriesLessonTypeId" class="rounded-md border border-slate-300 bg-transparent px-2 py-1.5 dark:border-slate-700">
                  <option v-for="type in lessonTypes" :key="type.id" :value="type.id">
                    {{ type.name }} ({{ type.duration_minutes }} мин)
                  </option>
                </select>
              </label>
              <button
                type="button"
                :disabled="isSavingSeries || !seriesLessonTypeId"
                class="rounded-md bg-brand-500 px-4 py-1.5 text-white disabled:opacity-50"
                @click="createSeries(student)"
              >
                Назначить
              </button>
            </div>
            <span class="text-sm text-slate-400">
              Первое занятие — в ближайший {{ WEEKDAYS[seriesWeekday].toLowerCase() }}, дальше каждую неделю.
              Занятия создаются на 8 недель вперёд; недели, где время уже занято, пропускаются.
            </span>
          </div>
        </div>
      </article>
    </div>

    <WhiteboardsModal
      v-if="boardsModalStudentId"
      :boards="boardsFor(boardsModalStudentId)"
      :student-id="boardsModalStudentId"
      :owner-name="students.find((s) => s.id === boardsModalStudentId) ? fullName(students.find((s) => s.id === boardsModalStudentId)!) : undefined"
      @changed="loadWhiteboards"
      @close="boardsModalStudentId = null"
    />
  </section>
  <DialogRoot v-if="seriesOverlap" :open="true" @update:open="(open) => !open && (seriesOverlap = null)">
    <DialogPortal>
      <DialogOverlay class="fixed inset-0 z-50 bg-black/50" />
      <DialogContent class="surface-card fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 p-5">
        <DialogTitle class="text-lg font-semibold">Накладки в еженедельной серии</DialogTitle>
        <DialogDescription class="mt-2 text-sm">
          Эти занятия пересекаются с выбранным временем. Если продолжить, серия сможет накладываться
          на другие занятия и при автоматическом продлении.
        </DialogDescription>
        <ul class="mt-3 max-h-56 list-disc overflow-auto pl-5 text-sm">
          <li v-for="conflict in seriesOverlap.conflicts" :key="conflict">{{ conflict }}</li>
        </ul>
        <div class="mt-4 flex flex-wrap justify-end gap-2">
          <button type="button" class="btn-outline" @click="seriesOverlap = null">Вернуться</button>
          <button type="button" class="btn-primary" @click="saveSeries({ ...seriesOverlap.payload, allow_overlap: true })">
            Всё равно назначить
          </button>
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
