import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import StudentsBlock from "@/components/tutor/StudentsBlock.vue";
import UserAvatar from "@/components/UserAvatar.vue";

const getMyStudentsWithStats = vi.fn();
const listMyWhiteboards = vi.fn();
const getMyLessonTypes = vi.fn(async (): Promise<unknown[]> => []);
const createManualBooking = vi.fn(async (): Promise<Record<string, unknown>> => ({}));

const setStudentMeetingLink = vi.fn(async (_id: string, _url: string | null) => undefined);

vi.mock("@/api/tutors", () => ({
  getMyStudentsWithStats: () => getMyStudentsWithStats(),
  setStudentMeetingLink: (id: string, url: string | null) => setStudentMeetingLink(id, url),
  createManagedStudent: vi.fn(async () => ({})),
  updateManagedStudent: vi.fn(async () => ({})),
  deleteManagedStudent: vi.fn(async () => undefined),
  setStudentNote: vi.fn(async () => undefined),
  createClaimLink: vi.fn(async () => ({ url: "", expires_at: "" })),
  getMyLessonTypes: () => getMyLessonTypes(),
}));

const listTutorRecurringSeries = vi.fn(async (): Promise<unknown[]> => []);

vi.mock("@/api/bookings", () => ({
  listTutorRecurringSeries: () => listTutorRecurringSeries(),
  createManualBooking: () => createManualBooking(),
  stopSeries: vi.fn(async () => ({})),
}));

vi.mock("@/api/whiteboards", () => ({
  listMyWhiteboards: () => listMyWhiteboards(),
  markWhiteboardUsed: vi.fn(async () => ({})),
  createWhiteboard: vi.fn(async () => ({})),
  updateWhiteboard: vi.fn(async () => ({})),
  deleteWhiteboard: vi.fn(async () => undefined),
}));

function student(overrides: Record<string, unknown> = {}) {
  return {
    id: "s-1",
    first_name: "Пётр",
    last_name: "Петров",
    patronymic: null,
    grade: 9,
    photo_url: null,
    is_managed: false,
    has_login: true,
    note: null,
    meeting_link: null,
    lessons_held: 3,
    no_shows: 0,
    last_lesson_at: "2026-09-01T10:00:00Z",
    next_lesson_at: null,
    homework_done: 0,
    homework_pending: 0,
    ...overrides,
  };
}

function mountBlock() {
  return mount(StudentsBlock, {
    global: { stubs: { RouterLink: { template: "<a><slot /></a>" } } },
  });
}

async function chooseSort(wrapper: ReturnType<typeof mountBlock>, label: string) {
  const select = wrapper.find("select");
  const option = select.findAll("option").find((o) => o.text().includes(label))!;
  await select.setValue(option.element.value);
}

describe("StudentsBlock", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listMyWhiteboards.mockResolvedValue([]);
    getMyStudentsWithStats.mockResolvedValue([student()]);
  });

  it("рисует кружок с буквой, когда у ученика нет фото", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ id: "s-1", first_name: "Пётр", photo_url: null }),
      student({ id: "s-2", first_name: "Анна", photo_url: "/files/user-photos/a.jpg" }),
    ]);

    const wrapper = mountBlock();
    await flushPromises();

    const avatars = wrapper.findAllComponents(UserAvatar);
    expect(avatars).toHaveLength(2);
    expect(avatars[0].text()).toBe("П");
    expect(avatars[1].find("img").exists()).toBe(true);
  });

  it("сортирует по ФИО, числу занятий и последнему занятию", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ id: "b", last_name: "Борисов", first_name: "Борис", lessons_held: 1, last_lesson_at: "2026-09-05T10:00:00Z" }),
      student({ id: "a", last_name: "Абрамов", first_name: "Антон", lessons_held: 9, last_lesson_at: "2026-08-01T10:00:00Z" }),
    ]);

    const wrapper = mountBlock();
    await flushPromises();

    await chooseSort(wrapper, "По ФИО");
    let names = wrapper.findAllComponents(UserAvatar).map((a) => a.props("name"));
    expect(names).toEqual(["Антон", "Борис"]);

    await chooseSort(wrapper, "По числу занятий");
    names = wrapper.findAllComponents(UserAvatar).map((a) => a.props("name"));
    expect(names).toEqual(["Антон", "Борис"]);

    await chooseSort(wrapper, "По последнему занятию");
    names = wrapper.findAllComponents(UserAvatar).map((a) => a.props("name"));
    expect(names).toEqual(["Борис", "Антон"]);
  });

  it("даёт поменять постоянную ссылку прямо в списке", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ meeting_link: "https://meet.example.com/old" }),
    ]);

    const wrapper = mountBlock();
    await flushPromises();

    await wrapper.findAll("button").find((b) => b.text() === "изменить")!.trigger("click");
    await wrapper.find('input[type="url"]').setValue("https://meet.example.com/new");
    await wrapper.findAll("button").find((b) => b.text() === "Сохранить")!.trigger("click");
    await flushPromises();

    expect(setStudentMeetingLink).toHaveBeenCalledWith("s-1", "https://meet.example.com/new");
  });

  it("пустым полем снимает постоянную ссылку", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ meeting_link: "https://meet.example.com/old" }),
    ]);

    const wrapper = mountBlock();
    await flushPromises();

    await wrapper.findAll("button").find((b) => b.text() === "изменить")!.trigger("click");
    await wrapper.find('input[type="url"]').setValue("   ");
    await wrapper.findAll("button").find((b) => b.text() === "Сохранить")!.trigger("click");
    await flushPromises();

    expect(setStudentMeetingLink).toHaveBeenCalledWith("s-1", null);
  });

  it("показывает постоянную ссылку на занятие и доски ученика", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ meeting_link: "https://meet.example.com/room" }),
    ]);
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
      // Чужая доска в карточку попадать не должна.
      {
        id: "wb-2",
        tutor_id: "t-1",
        student_id: "s-9",
        group_id: null,
        url: "https://miro.com/app/board/2",
        title: "Чужая",
        last_used_at: "2026-09-01T10:00:00Z",
      },
    ]);

    const wrapper = mountBlock();
    await flushPromises();

    // Заметная кнопка, как в карточке занятия, а сам адрес - подписью под ней.
    const link = wrapper.find("[data-meeting-link]");
    expect(link.attributes("href")).toBe("https://meet.example.com/room");
    expect(link.text()).toContain("Перейти на занятие");
    expect(wrapper.text()).toContain("https://meet.example.com/room");
    expect(wrapper.text()).toContain("Алгебра");
    expect(wrapper.text()).not.toContain("Чужая");
  });

  it("говорит репетитору, что повтор не получился", async () => {
    // Раньше форма молча закрывалась, хотя назначено было одно занятие, а не серия.
    getMyLessonTypes.mockResolvedValue([
      { id: "lt-1", tutor_id: "t-1", name: "Занятие", format: "individual", duration_minutes: 60, price: 1000, is_active: true },
    ]);
    createManualBooking.mockResolvedValue({ id: "b-1", recurring_series_id: null, recurring_created: 0 });
    const wrapper = mountBlock();
    await flushPromises();

    await wrapper.findAll("button").find((b) => b.text().includes("Еженедельное занятие"))!.trigger("click");
    await flushPromises();
    await wrapper.findAll("button").find((b) => b.text() === "Назначить")!.trigger("click");
    await flushPromises();

    expect(createManualBooking).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Еженедельные занятия не назначены");
  });

  it("ищет по имени без учёта регистра и «ё»", async () => {
    getMyStudentsWithStats.mockResolvedValue([
      student({ id: "a", first_name: "Алёна", last_name: "Смирнова" }),
      student({ id: "b", first_name: "Борис", last_name: "Петров" }),
    ]);
    const wrapper = mountBlock();
    await flushPromises();

    await wrapper.find('input[type="search"]').setValue("алена смир");
    expect(wrapper.findAll("[data-student-card]")).toHaveLength(1);
    expect(wrapper.text()).toContain("Смирнова Алёна");

    await wrapper.find('input[type="search"]').setValue("никто");
    expect(wrapper.findAll("[data-student-card]")).toHaveLength(0);
    expect(wrapper.text()).toContain("Никого не нашлось");
  });

  it("показывает недели серии, пропущенные из-за занятого времени", async () => {
    listTutorRecurringSeries.mockResolvedValue([
      {
        id: "rs-1",
        tutor_id: "t-1",
        student_id: "s-1",
        lesson_type_id: "lt-1",
        weekday: 1,
        start_time: "18:00:00",
        is_active: true,
        lesson_type_name: "Информатика",
        student_display_name: "Петров Пётр",
        skipped_weeks: [{ date: "2026-12-01", conflicts: ["01.12 18:00-19:00 (Сидорова Анна)"] }],
      },
    ]);
    const wrapper = mountBlock();
    await flushPromises();

    const series = wrapper.find("[data-series]");
    expect(series.text()).toContain("Вторник, 18:00");
    expect(series.find("[data-series-conflicts]").text()).toContain("Сидорова Анна");
    expect(series.find("[data-series-conflicts]").text()).toContain("1 декабря");
  });
});
