import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import StudentBookingDetailsModal from "@/components/student/StudentBookingDetailsModal.vue";

const push = vi.fn();
const cancelBooking = vi.fn(async (_id: string) => ({}));

vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/api/bookings", () => ({
  cancelBooking: (id: string) => cancelBooking(id),
  deleteBooking: vi.fn(),
  updateBooking: vi.fn(),
}));
vi.mock("@/api/whiteboards", () => ({ markWhiteboardUsed: vi.fn(async () => ({})) }));

function booking(overrides: Record<string, unknown> = {}) {
  const start = new Date(Date.now() + 48 * 3600 * 1000);
  return {
    id: "bk-1",
    tutor_id: "t-1",
    student_id: "s-1",
    lesson_type_id: "lt-1",
    status: "scheduled",
    is_manual_block: false,
    meeting_link: "https://meet.example.com/room",
    notes: null,
    recurring_series_id: "rs-1",
    lesson_type_name: "Математика",
    lesson_type_format: "individual",
    tutor_display_name: "Иванова Анна",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 3600 * 1000).toISOString(),
    ...overrides,
  };
}

const board = { id: "wb-1", tutor_id: "t-1", student_id: "s-1", group_id: null, url: "https://miro.com/1", title: "Алгебра", last_used_at: "2026-11-01T10:00:00Z" };

function mountModal(props: Record<string, unknown> = {}) {
  setActivePinia(createPinia());
  return mount(StudentBookingDetailsModal, {
    props: { booking: booking(), whiteboards: [board], homework: [], ...props } as never,
    attachTo: document.body,
  });
}

describe("StudentBookingDetailsModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.body.innerHTML = "";
  });

  it("показывает репетитора, крупную ссылку, доску и статус ДЗ", async () => {
    const wrapper = mountModal({ homework: [{ status: "pending" }, { status: "done" }] });
    await flushPromises();
    const body = document.body;

    expect(body.textContent).toContain("Иванова Анна");
    expect(body.textContent).toContain("еженедельно");
    expect(body.querySelector("[data-meeting-link]")!.getAttribute("href")).toBe("https://meet.example.com/room");
    expect(body.querySelector("[data-board-single]")!.textContent).toContain("Алгебра");
    expect(body.querySelector("[data-homework]")!.textContent).toContain("не выполнено: 1");

    (body.querySelector("[data-homework]") as HTMLElement).click();
    expect(push).toHaveBeenCalledWith({ path: "/cabinet", query: { tab: "homework" } });
    wrapper.unmount();
  });

  it("переносит и отменяет занятие", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const wrapper = mountModal();
    await flushPromises();
    const button = (label: string) =>
      [...document.body.querySelectorAll("button")].find((b) => b.textContent?.includes(label)) as HTMLElement;

    button("Перенести").click();
    expect(wrapper.emitted("reschedule-requested")![0][0]).toMatchObject({ id: "bk-1" });

    button("Отменить занятие").click();
    await flushPromises();
    expect(cancelBooking).toHaveBeenCalledWith("bk-1");
    expect(wrapper.emitted("close")).toBeTruthy();
    wrapper.unmount();
  });

  it("прошедшее занятие управлять не даёт", async () => {
    const start = new Date(Date.now() - 48 * 3600 * 1000);
    const wrapper = mountModal({
      booking: booking({ start_at: start.toISOString(), end_at: new Date(start.getTime() + 3600 * 1000).toISOString() }),
    });
    await flushPromises();
    expect(document.body.textContent).toContain("Занятие уже прошло.");
    expect([...document.body.querySelectorAll("button")].some((b) => b.textContent?.includes("Отменить занятие"))).toBe(false);
    wrapper.unmount();
  });
});
