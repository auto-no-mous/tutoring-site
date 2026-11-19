<script setup lang="ts">
import { Ban, BookOpen, CalendarClock, Repeat, Video, X } from "lucide-vue-next";
import { DialogClose, DialogContent, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from "reka-ui";
import { computed, toRef } from "vue";
import { useRouter } from "vue-router";

import type { Whiteboard } from "@/api/whiteboards";
import WhiteboardBlock from "@/components/WhiteboardBlock.vue";
import { bookingDurationMinutes, useBookingActions } from "@/composables/useBookingActions";
import type { Booking } from "@/types/booking";
import type { StudentHomework } from "@/types/homework";
import { formatLongDate, formatTime } from "@/utils/time";

// Окно занятия из недельного вида ученика - то же, что окно репетитора
// (tutor/BookingDetailsModal): крупная ссылка на занятие, доска, домашнее задание и
// управление на виду, а не под раскрывашкой, как в компактной карточке списка.
const props = defineProps<{
  booking: Booking;
  whiteboards: Whiteboard[];
  // Задания ученика от этого репетитора - статус считается по ним, как у репетитора:
  // общий по паре, а не по конкретному занятию.
  homework: StudentHomework[];
}>();
const emit = defineEmits<{ close: []; changed: []; "reschedule-requested": [Booking] }>();

const router = useRouter();
const { isBusy, cancel } = useBookingActions(toRef(props, "booking"), () => emit("changed"));

const isOver = computed(() => new Date(props.booking.end_at) < new Date());
const isNow = computed(() => Date.now() >= new Date(props.booking.start_at).getTime() && !isOver.value);

const FORMAT_LABELS: Record<string, string> = { individual: "Индивидуальное", group: "Групповое" };

const pendingCount = computed(() => props.homework.filter((item) => item.status === "pending").length);
const homeworkState = computed(() => {
  if (props.homework.length === 0) {
    return { label: "заданий нет", style: "border-slate-300 text-slate-600 dark:border-slate-700 dark:text-slate-300" };
  }
  if (pendingCount.value > 0) {
    return {
      label: `не выполнено: ${pendingCount.value}`,
      style: "border-amber-400 bg-amber-50 text-amber-800 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-300",
    };
  }
  return {
    label: "всё выполнено",
    style: "border-green-400 bg-green-50 text-green-800 dark:border-green-700 dark:bg-green-950 dark:text-green-300",
  };
});

function openHomework(): void {
  emit("close");
  router.push({ path: "/cabinet", query: { tab: "homework" } });
}

const ACTION =
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-md border border-slate-300 px-3 py-1.5 disabled:opacity-50 dark:border-slate-700";

// Отменённое занятие из недели пропадает - окно о нём закрываем.
async function onCancel(): Promise<void> {
  if (await cancel()) emit("close");
}
</script>

<template>
  <DialogRoot :open="true" @update:open="(open) => !open && emit('close')">
    <DialogPortal>
      <DialogOverlay
        class="fixed inset-0 z-50 bg-black/40 data-[state=closed]:animate-fade-out data-[state=open]:animate-fade-in"
      />
      <DialogContent
        class="fixed left-1/2 top-1/2 z-50 flex max-h-[90vh] w-[calc(100%-2rem)] max-w-3xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-y-auto rounded-2xl bg-white shadow-xl
          data-[state=closed]:animate-pop-out data-[state=open]:animate-pop-in dark:bg-slate-900"
        :aria-describedby="undefined"
      >
        <div class="rounded-t-2xl bg-brand-50 px-6 pb-4 pt-5 dark:bg-brand-900/30">
          <div class="flex items-start justify-between gap-4">
            <div>
              <div class="text-sm font-medium text-brand-700 dark:text-brand-300">{{ formatLongDate(booking.start_at) }}</div>
              <DialogTitle class="mt-0.5 text-3xl font-semibold tabular-nums">
                {{ formatTime(booking.start_at) }}–{{ formatTime(booking.end_at) }}
                <span class="text-base font-normal text-slate-500">МСК</span>
              </DialogTitle>
            </div>
            <DialogClose class="rounded-md p-1 text-slate-400 hover:bg-white/60 hover:text-slate-600 dark:hover:bg-slate-800 dark:hover:text-slate-200">
              <X class="h-5 w-5" />
            </DialogClose>
          </div>
          <div class="mt-3 flex flex-wrap gap-1.5 text-xs">
            <span v-if="isNow" class="rounded-full bg-brand-500 px-2 py-0.5 font-medium text-white">Идёт сейчас</span>
            <span v-else-if="isOver" class="rounded-full bg-slate-200 px-2 py-0.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300">Прошло</span>
            <span v-if="booking.recurring_series_id" class="inline-flex items-center gap-1 rounded-full bg-white px-2 py-0.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
              <Repeat class="h-3 w-3" />еженедельно
            </span>
            <span class="rounded-full bg-white px-2 py-0.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
              {{ booking.lesson_type_name ?? "Занятие" }} · {{ bookingDurationMinutes(booking) }} мин<template v-if="booking.lesson_type_format">
                · {{ FORMAT_LABELS[booking.lesson_type_format] }}</template>
            </span>
          </div>
        </div>

        <div class="flex flex-col gap-5 px-6 py-5">
          <div>
            <div class="text-xs font-medium tracking-wide text-slate-400 uppercase">Репетитор</div>
            <div class="text-xl font-semibold">{{ booking.tutor_display_name ?? "—" }}</div>
          </div>

          <div class="flex flex-col gap-3">
            <a
              v-if="booking.meeting_link"
              :href="booking.meeting_link"
              target="_blank"
              rel="noopener noreferrer"
              data-meeting-link
              class="inline-flex items-center justify-center gap-2 rounded-lg bg-brand-500 px-4 py-2.5 font-medium text-white transition-colors hover:bg-brand-600"
            >
              <Video class="h-5 w-5" />Перейти на занятие
            </a>
            <div
              v-else
              class="inline-flex items-center justify-center gap-2 rounded-lg border border-dashed border-slate-300 px-4 py-2.5 text-slate-500 dark:border-slate-700"
            >
              <Video class="h-5 w-5" />Репетитор ещё не указал ссылку на занятие
            </div>

            <div class="grid gap-3 sm:grid-cols-2">
              <WhiteboardBlock :boards="whiteboards" empty-text="Репетитор пока не добавил доску." />
              <button
                type="button"
                data-homework
                class="flex flex-col items-start gap-1 rounded-lg border p-3 text-left transition-colors hover:brightness-95"
                :class="homeworkState.style"
                @click="openHomework"
              >
                <span class="inline-flex items-center gap-1 text-xs font-medium tracking-wide uppercase opacity-70">
                  <BookOpen class="h-3.5 w-3.5" />Домашнее задание
                </span>
                <span class="font-medium">{{ homeworkState.label }}</span>
                <span class="text-sm opacity-70">Открыть вкладку «ДЗ»</span>
              </button>
            </div>
          </div>

          <div class="border-t border-slate-200 pt-4 dark:border-slate-800">
            <div class="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">Управление</div>
            <p v-if="isOver" class="text-sm text-slate-500">Занятие уже прошло.</p>
            <div v-else class="flex flex-wrap items-center gap-2 text-sm">
              <button
                type="button"
                :class="ACTION"
                :disabled="isBusy"
                @click="emit('reschedule-requested', booking)"
              >
                <CalendarClock class="h-4 w-4 shrink-0" />Перенести
              </button>
              <button
                type="button"
                :class="[ACTION, 'ml-auto border-red-300 text-red-600 dark:border-red-800']"
                :disabled="isBusy"
                @click="onCancel"
              >
                <Ban class="h-4 w-4 shrink-0" />Отменить занятие
              </button>
            </div>
          </div>
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
