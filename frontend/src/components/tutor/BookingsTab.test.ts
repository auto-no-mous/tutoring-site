import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createManagedStudent, getMyStudents } from "@/api/tutors";
import BookingCard from "@/components/BookingCard.vue";
import BookingDetailsModal from "@/components/tutor/BookingDetailsModal.vue";
import BookingsTab from "@/components/tutor/BookingsTab.vue";
import RescheduleModal from "@/components/RescheduleModal.vue";
import GroupOccurrenceDetailsModal from "@/components/tutor/GroupOccurrenceDetailsModal.vue";
import TutorGroupOccurrenceCard from "@/components/tutor/TutorGroupOccurrenceCard.vue";

const createManualBooking = vi.fn();
const listTutorBookings = vi.fn(async () => []);
const listMyWhiteboards = vi.fn(async () => []);
const listMyGroupOccurrences = vi.fn(async (): Promise<unknown[]> => []);
const setBookingOutcome = vi.fn(async (_id: string, _outcome: string) => ({}));

vi.mock("@/api/bookings", () => ({
  createManualBooking: (payload: unknown) => createManualBooking(payload),
  listTutorBookings: () => listTutorBookings(),
  setBookingOutcome: (id: string, outcome: string) => setBookingOutcome(id, outcome),
}));

vi.mock("@/api/whiteboards", () => ({
  listMyWhiteboards: () => listMyWhiteboards(),
  markWhiteboardUsed: vi.fn(async () => ({})),
}));

vi.mock("@/api/groups", () => ({
  createOccurrence: vi.fn(async () => ({})),
  listMyGroups: vi.fn(async () => []),
  listMyGroupOccurrences: () => listMyGroupOccurrences(),
  updateOccurrence: vi.fn(async () => ({})),
}));

vi.mock("@/api/homework", () => ({
  getMyStudentsHomeworkStatus: vi.fn(async () => ({})),
}));

vi.mock("@/api/tutors", () => ({
  createManagedStudent: vi.fn(async () => ({ id: "s-1" })),
  getManualBookingDates: vi.fn(async () => []),
  getManualBookingSlots: vi.fn(async () => []),
  getMyLessonTypes: vi.fn(async () => [
    {
      id: "lt-1",
      tutor_id: "t-1",
      name: "Занятие",
      format: "individual",
      duration_minutes: 60,
      price: 1000,
      is_active: true,
    },
  ]),
  getMyStudents: vi.fn(async () => []),
}));

// BookingScheduleGroups не заглушается: именно он рендерит слот с карточками, и без
// него до BookingCard дело не доходит.
function mountTab() {
  setActivePinia(createPinia());
  return mount(BookingsTab, {
    global: {
      stubs: {
        BookingCard: true,
        BookingDetailsModal: true,
        RescheduleModal: true,
        TutorGroupOccurrenceCard: true,
        GroupOccurrenceDetailsModal: true,
        RouterLink: { template: "<a><slot /></a>" },
      },
    },
  });
}

function bookingAt(offsetHours: number, overrides: Record<string, unknown> = {}) {
  const start = new Date(Date.now() + offsetHours * 3600 * 1000);
  return {
    ...futureBooking(),
    id: `bk-${offsetHours}`,
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 3600 * 1000).toISOString(),
    ...overrides,
  };
}

function futureBooking() {
  const start = new Date(Date.now() + 24 * 3600 * 1000);
  return {
    id: "bk-1",
    tutor_id: "t-1",
    student_id: "s-1",
    lesson_type_id: "lt-1",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 3600 * 1000).toISOString(),
    status: "scheduled",
    is_manual_block: false,
    booked_by: "tutor",
    meeting_link: null,
    notes: null,
    recurring_series_id: null,
    cancelled_by: null,
    cancelled_at: null,
    cancel_reason: null,
    rescheduled_from_id: null,
    outcome: null,
    student_display_name: "Петров Пётр",
  };
}

/** Открывает форму и задаёт дату со временем через поля «другая дата/время». */
async function fillForm(wrapper: ReturnType<typeof mountTab>): Promise<void> {
  const button = (text: string) => wrapper.findAll("button").find((b) => b.text().includes(text))!;
  // Кнопки-переключатели панелей называются «Выбрать дату…»/«Выбрать время…», а
  // подтверждение внутри панели - просто «Выбрать»: ищем по точному совпадению,
  // иначе совпадёт переключатель.
  const exactButton = (text: string) =>
    wrapper.findAll("button").find((b) => b.text().trim() === text)!;

  await button("Резерв / запись вручную").trigger("click");
  await button("Выбрать дату").trigger("click");
  await wrapper.find('input[type="date"]').setValue("2099-01-05");
  await exactButton("Выбрать").trigger("click");
  await button("Выбрать время").trigger("click");
  await wrapper.find('input[type="time"]').setValue("18:00");
  await exactButton("Выбрать").trigger("click");
}

describe("BookingsTab: ручная запись", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getMyStudents).mockResolvedValue([]);
    createManualBooking.mockResolvedValue({});
  });

  it("выбирает нового ученика без аккаунта и показывает его при следующей записи даже после первых 20 строк", async () => {
    const students = Array.from({ length: 20 }, (_, i) => ({
      id: `student-${i}`, first_name: "Иван", last_name: `Ученик ${i}`,
      grade: null, last_lesson_at: "2026-01-05T12:00:00Z",
    }));
    const created = {
      id: "new-id", first_name: "Мария", last_name: "Иванова", patronymic: null, grade: 7,
      is_managed: true, has_login: false, photo_url: null, note: null, meeting_link: null,
      lessons_held: 0, no_shows: 0, homework_done: 0, homework_pending: 0,
      last_lesson_at: null, next_lesson_at: null,
    };
    vi.mocked(getMyStudents).mockResolvedValueOnce(students).mockResolvedValue([...students, created]);
    vi.mocked(createManagedStudent).mockResolvedValueOnce(created);

    const wrapper = mountTab();
    await flushPromises();
    await fillForm(wrapper);
    const picker = wrapper.get("form select");
    await picker.setValue("new-student");
    await wrapper.get('input[placeholder="Фамилия"]').setValue("Иванова");
    await wrapper.get('input[placeholder="Имя"]').setValue("Мария");
    await wrapper.get('input[placeholder="Отчество"] + select').setValue("7");
    await wrapper.findAll("button").find((b) => b.text() === "Создать и выбрать")!.trigger("click");
    await flushPromises();

    expect(picker.get("option:checked").text()).toBe("Иванова Мария, 7-й класс");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(createManualBooking).toHaveBeenCalledWith(expect.objectContaining({ student_id: created.id }));
    wrapper.unmount();

    const reopened = mountTab();
    await flushPromises();
    await reopened.findAll("button").find((b) => b.text().includes("Резерв / запись вручную"))!.trigger("click");
    expect(reopened.get('form option[value="student:new-id"]').text()).toBe("Иванова Мария, 7-й класс");
    reopened.unmount();
  });

  it("отправляет allow_overlap булевым, а не событием формы", async () => {
    // Регрессия: обработчик был привязан как @submit.prevent="createBlock", из-за
    // чего первым аргументом приходило событие submit, уезжало в allow_overlap и
    // сервер отвергал любую запись как невалидную.
    const wrapper = mountTab();
    await flushPromises();
    await fillForm(wrapper);

    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(createManualBooking).toHaveBeenCalledTimes(1);
    const payload = createManualBooking.mock.calls[0][0];
    expect(payload.allow_overlap).toBe(false);
    expect(payload.start_at).toMatch(/^2099-01-05T15:00/);
  });

  it("после подтверждения пересечения повторяет запрос с allow_overlap", async () => {
    createManualBooking.mockRejectedValueOnce(
      Object.assign(new Error("conflict"), {
        isAxiosError: true,
        response: { status: 409, data: { detail: "Время пересекается с: 05.01 18:00-19:00 (Иванов Иван)" } },
      }),
    );

    const wrapper = mountTab();
    await flushPromises();
    await fillForm(wrapper);

    await wrapper.find("form").trigger("submit");
    await flushPromises();

    // Отказ показывается как выбор, а не как ошибка формы.
    expect(wrapper.text()).toContain("Время пересекается с: 05.01 18:00-19:00 (Иванов Иван)");

    const confirm = wrapper.findAll("button").find((b) => b.text() === "Всё равно создать")!;
    await confirm.trigger("click");
    await flushPromises();

    expect(createManualBooking).toHaveBeenCalledTimes(2);
    expect(createManualBooking.mock.calls[1][0].allow_overlap).toBe(true);
  });
});

describe("BookingsTab: доски на карточках", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listTutorBookings.mockResolvedValue([futureBooking()] as never);
    listMyWhiteboards.mockResolvedValue([] as never);
  });

  it("отдаёт карточке доски ученика сразу при открытии вкладки", async () => {
    // Регрессия: список досок грузился только после их правки, поэтому после
    // перезагрузки страницы карточка оставалась без ссылок.
    listMyWhiteboards.mockResolvedValue([
      {
        id: "wb-1",
        tutor_id: "t-1",
        student_id: "s-1",
        group_id: null,
        url: "https://miro.com/app/board/1",
        title: "Алгебра",
        last_used_at: "2026-09-01T10:00:00Z",
      },
    ] as never);

    const wrapper = mountTab();
    await flushPromises();

    expect(listMyWhiteboards).toHaveBeenCalled();
    const card = wrapper.findComponent(BookingCard);
    expect(card.exists()).toBe(true);
    const boards = card.props("whiteboards") ?? [];
    expect(boards).toHaveLength(1);
    expect(boards[0].title).toBe("Алгебра");
  });

  it("не отдаёт карточке чужие доски", async () => {
    listMyWhiteboards.mockResolvedValue([
      {
        id: "wb-2",
        tutor_id: "t-1",
        student_id: "s-2",
        group_id: null,
        url: "https://miro.com/app/board/2",
        title: null,
        last_used_at: "2026-09-01T10:00:00Z",
      },
    ] as never);

    const wrapper = mountTab();
    await flushPromises();

    expect(wrapper.findComponent(BookingCard).props("whiteboards")).toEqual([]);
  });
});

describe("BookingsTab: история занятий", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listMyWhiteboards.mockResolvedValue([] as never);
  });

  async function openHistory() {
    const wrapper = mountTab();
    await flushPromises();
    const button = wrapper.findAll("button").find((b) => b.text() === "История занятий")!;
    await button.trigger("click");
    return wrapper;
  }

  it("показывает только прошедшие состоявшиеся занятия, свежие сверху", async () => {
    listTutorBookings.mockResolvedValue([
      bookingAt(-24, { id: "вчера", student_display_name: "Вчерашний" }),
      bookingAt(-24 * 7, { id: "неделю назад", student_display_name: "Давний" }),
      bookingAt(48, { id: "будущее", student_display_name: "Будущий" }),
      // Ровно случай из жалобы: отмена занятия, которое было бы через два месяца,
      // не должна оказываться в истории, да ещё и сверху.
      bookingAt(24 * 60, {
        id: "отменённое будущее",
        status: "cancelled_by_student",
        student_display_name: "Отменивший",
      }),
    ] as never);

    const wrapper = await openHistory();
    const text = wrapper.text();

    expect(text).toContain("Вчерашний");
    expect(text).toContain("Давний");
    expect(text).not.toContain("Будущий");
    expect(text).not.toContain("Отменивший");
    expect(text.indexOf("Вчерашний")).toBeLessThan(text.indexOf("Давний"));
  });

  it("прячет расписание, пока открыта история, и возвращает обратно", async () => {
    listTutorBookings.mockResolvedValue([bookingAt(48, { student_display_name: "Будущий" })] as never);

    const wrapper = await openHistory();
    expect(wrapper.findComponent(BookingCard).exists()).toBe(false);

    const back = wrapper.findAll("button").find((b) => b.text().includes("К расписанию"))!;
    await back.trigger("click");
    expect(wrapper.findComponent(BookingCard).exists()).toBe(true);
  });

  it("по фильтру показывает отменённые", async () => {
    listTutorBookings.mockResolvedValue([
      bookingAt(-24, { id: "состоялось", student_display_name: "Пришедший" }),
      bookingAt(-48, {
        id: "отменено",
        status: "cancelled_by_tutor",
        student_display_name: "Отменённый",
      }),
    ] as never);

    const wrapper = await openHistory();
    expect(wrapper.text()).not.toContain("Отменённый");

    const filter = wrapper.findAll("button").find((b) => b.text().includes("Отменённые"))!;
    await filter.trigger("click");

    expect(wrapper.text()).toContain("Отменённый");
    expect(wrapper.text()).not.toContain("Пришедший");
  });

  it("позволяет отметить, что ученик не явился", async () => {
    listTutorBookings.mockResolvedValue([
      bookingAt(-24, { id: "bk-past", student_display_name: "Прогульщик" }),
    ] as never);

    const wrapper = await openHistory();
    const select = wrapper.find("select");
    expect(select.exists()).toBe(true);

    await select.setValue("student_no_show");
    await flushPromises();

    expect(setBookingOutcome).toHaveBeenCalledWith("bk-past", "student_no_show");
  });
});

describe("BookingsTab: недельный вид", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    listTutorBookings.mockResolvedValue([bookingAt(2)] as never);
    vi.mocked(getMyStudents).mockResolvedValue([
      { id: "s-1", first_name: "Пётр", last_name: "Петров", grade: 7, last_lesson_at: null },
    ]);
  });

  const toggle = (wrapper: ReturnType<typeof mountTab>, label: string) =>
    wrapper.find('[aria-label="Вид расписания"]').findAll("button").find((b) => b.text() === label)!;

  it("выделяет обе записи при накладке в списке и недельной сетке", async () => {
    listTutorBookings.mockResolvedValue([bookingAt(2), bookingAt(2.5), bookingAt(4)] as never);
    const wrapper = mountTab();
    await flushPromises();
    expect(wrapper.findAllComponents(BookingCard)).toHaveLength(3);
    expect(wrapper.text().match(/Накладка/g)).toHaveLength(2);
    await toggle(wrapper, "Неделя").trigger("click");
    const rows = wrapper.findAll("[data-day] button");
    expect(rows).toHaveLength(3);
    expect(rows.filter((row) => row.text().includes("Накладка"))).toHaveLength(2);
  });

  it("переключается на сетку по неделям: время, фамилия и имя, класс", async () => {
    const wrapper = mountTab();
    await flushPromises();
    expect(wrapper.find("[data-week]").exists()).toBe(false);

    await toggle(wrapper, "Неделя").trigger("click");

    const week = wrapper.find('[data-week="Текущая неделя"], [data-week="Следующая неделя"]');
    expect(week.findAll("[data-day]")).toHaveLength(7);
    const row = wrapper.find("[data-day] button");
    expect(row.text()).toContain("Петров Пётр");
    expect(row.text()).toContain("7 кл.");
    expect(wrapper.findComponent(BookingCard).exists()).toBe(false);
  });

  it("запоминает выбранный вид", async () => {
    const first = mountTab();
    await flushPromises();
    await toggle(first, "Неделя").trigger("click");
    first.unmount();

    const second = mountTab();
    await flushPromises();
    expect(second.find("[data-week]").exists()).toBe(true);
  });

  it("строка открывает окно занятия, а перенос из него - окно переноса", async () => {
    localStorage.setItem("tutor-bookings-layout", "week");
    const wrapper = mountTab();
    await flushPromises();

    await wrapper.find("[data-day] button").trigger("click");
    const details = wrapper.findComponent(BookingDetailsModal);
    expect(details.props("booking").id).toBe("bk-2");
    expect(details.props("studentName")).toBe("Петров Пётр");
    expect(details.props("studentGrade")).toBe(7);

    details.vm.$emit("reschedule-requested", details.props("booking"));
    await flushPromises();
    expect(wrapper.findComponent(BookingDetailsModal).exists()).toBe(false);
    expect(wrapper.findComponent(RescheduleModal).exists()).toBe(true);
  });

  it("закрывает окно, когда занятие пропало из расписания", async () => {
    localStorage.setItem("tutor-bookings-layout", "week");
    const wrapper = mountTab();
    await flushPromises();
    await wrapper.find("[data-day] button").trigger("click");

    listTutorBookings.mockResolvedValue([bookingAt(2, { status: "cancelled_by_tutor" })] as never);
    wrapper.findComponent(BookingDetailsModal).vm.$emit("changed");
    await flushPromises();

    expect(wrapper.findComponent(BookingDetailsModal).exists()).toBe(false);
  });

  it("отмечает в сетке занятия с примечанием", async () => {
    listTutorBookings.mockResolvedValue([bookingAt(2, { notes: "начать с дробей" }), bookingAt(5)] as never);
    localStorage.setItem("tutor-bookings-layout", "week");
    const wrapper = mountTab();
    await flushPromises();

    const marks = wrapper.findAll("[data-note]");
    expect(marks).toHaveLength(1);
    expect(marks[0].attributes("title")).toBe("начать с дробей");
  });
});

describe("BookingsTab: занятия групп", () => {
  function occurrenceAt(offsetHours: number, overrides: Record<string, unknown> = {}) {
    const start = new Date(Date.now() + offsetHours * 3600 * 1000);
    return {
      id: `occ-${offsetHours}`,
      group_id: "g-1",
      start_at: start.toISOString(),
      end_at: new Date(start.getTime() + 90 * 60 * 1000).toISOString(),
      status: "scheduled",
      original_start_at: null,
      group_name: "ЕГЭ-11",
      meeting_link: null,
      member_count: 4,
      ...overrides,
    };
  }

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    listTutorBookings.mockResolvedValue([bookingAt(5)] as never);
    listMyGroupOccurrences.mockResolvedValue([
      occurrenceAt(2),
      occurrenceAt(3, { id: "occ-cancelled", status: "cancelled", group_name: "Отменённая" }),
    ]);
  });

  afterEach(() => {
    listMyGroupOccurrences.mockResolvedValue([]);
  });

  it("показывает занятия групп в списке рядом с записями, без отменённых", async () => {
    // Жалоба: групповые занятия не попадали в общий список занятий репетитора.
    const wrapper = mountTab();
    await flushPromises();

    const cards = wrapper.findAllComponents(TutorGroupOccurrenceCard);
    expect(cards).toHaveLength(1);
    expect(cards[0].props("occurrence").id).toBe("occ-2");
    expect(wrapper.findComponent(BookingCard).exists()).toBe(true);
  });

  it("показывает занятия групп в недельной сетке", async () => {
    localStorage.setItem("tutor-bookings-layout", "week");
    const wrapper = mountTab();
    await flushPromises();

    const rows = wrapper.findAll("[data-group-occurrence]");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("Группа «ЕГЭ-11»");
    expect(wrapper.text()).not.toContain("Отменённая");

    await rows[0].trigger("click");
    expect(wrapper.findComponent(BookingDetailsModal).exists()).toBe(false);
    const details = wrapper.findComponent(GroupOccurrenceDetailsModal);
    expect(details.props("occurrence").id).toBe("occ-2");

    details.vm.$emit("close");
    await flushPromises();
    expect(wrapper.findComponent(GroupOccurrenceDetailsModal).exists()).toBe(false);
  });
});

describe("BookingsTab: горизонт расписания", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    listTutorBookings.mockResolvedValue([] as never);
  });

  it("внизу и списка, и недельной сетки сказано, что расписание - на 8 недель", async () => {
    const list = mountTab();
    await flushPromises();
    expect(list.find("[data-schedule-horizon]").text()).toBe("Расписание отображается на 8 недель вперёд.");
    list.unmount();

    localStorage.setItem("tutor-bookings-layout", "week");
    const week = mountTab();
    await flushPromises();
    expect(week.find("[data-schedule-horizon]").exists()).toBe(true);
  });
});
