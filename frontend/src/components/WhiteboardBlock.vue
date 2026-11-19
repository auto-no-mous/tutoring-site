<script setup lang="ts">
import { PencilLine, Presentation } from "lucide-vue-next";

import { markWhiteboardUsed, type Whiteboard } from "@/api/whiteboards";
import WhiteboardLinks from "@/components/WhiteboardLinks.vue";

// Ячейка «Доска» в окнах занятия и в карточке ученика - соседка блока «ДЗ»,
// «Участники» или ссылки на занятие в сетке из двух колонок.
//
// Доска у ученика почти всегда одна, и тогда рамка-контейнер вокруг одной кнопки
// лишняя: ссылка сама становится плиткой на всю ячейку, той же высоты, что и соседний
// блок. Контейнер со списком нужен, только когда досок несколько (или их нет вовсе и
// надо предложить добавить).
defineProps<{ boards: Whiteboard[]; canManage?: boolean; emptyText?: string }>();
const emit = defineEmits<{ manage: [] }>();

function boardLabel(board: Whiteboard): string {
  return board.title?.trim() || "Доска";
}

function onOpen(board: Whiteboard): void {
  markWhiteboardUsed(board.id).catch(() => {});
}

const LABEL = "text-xs font-medium tracking-wide uppercase";
</script>

<template>
  <div v-if="boards.length === 1" class="relative h-full" data-board-single>
    <a
      :href="boards[0].url"
      target="_blank"
      rel="noopener noreferrer"
      class="flex h-full flex-col items-start gap-1 rounded-lg border border-brand-300 bg-brand-50 p-3 text-brand-800 transition-colors hover:bg-brand-100 dark:border-brand-700 dark:bg-brand-900/30 dark:text-brand-200 dark:hover:bg-brand-900/50"
      @click="onOpen(boards[0])"
    >
      <span :class="LABEL" class="inline-flex items-center gap-1 opacity-70">
        <Presentation class="h-3.5 w-3.5" />Доска
      </span>
      <span class="font-medium" :class="canManage ? 'pr-8' : ''">{{ boardLabel(boards[0]) }}</span>
      <span class="text-sm opacity-70">Открыть доску</span>
    </a>
    <button
      v-if="canManage"
      type="button"
      class="absolute top-2 right-2 rounded-md p-1.5 text-brand-700 transition-colors hover:bg-white/70 dark:text-brand-300 dark:hover:bg-slate-800"
      title="Изменить доски"
      aria-label="Изменить доски"
      @click="emit('manage')"
    >
      <PencilLine class="h-4 w-4" />
    </button>
  </div>

  <div v-else class="flex flex-col gap-1.5 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
    <span :class="LABEL" class="text-slate-400">Доска</span>
    <WhiteboardLinks
      v-if="boards.length > 0 || canManage"
      :boards="boards"
      :can-manage="canManage"
      size="lg"
      @manage="emit('manage')"
    />
    <span v-else class="text-sm text-slate-400">{{ emptyText ?? "Досок пока нет." }}</span>
  </div>
</template>
