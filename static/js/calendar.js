// Any <div data-calendar="address"> becomes a themed calendar fed from that address.
(function () {
  "use strict";
  document.querySelectorAll("[data-calendar]").forEach((element) => {
    const narrow = window.matchMedia("(max-width: 700px)").matches;
    const calendar = new window.FullCalendar.Calendar(element, {
      initialView: narrow ? "listMonth" : "dayGridMonth",
      headerToolbar: { left: "title", right: "today prev,next dayGridMonth,listMonth" },
      buttonText: { today: "Today", dayGridMonth: "Month", listMonth: "List" },
      height: "auto",
      firstDay: 0,
      dayMaxEvents: 4,
      displayEventTime: "times" in element.dataset,
      eventDisplay: "block",
      eventTimeFormat: { hour: "numeric", minute: "2-digit", meridiem: "short" },
      noEventsText: "Nothing in this month",
      events: element.dataset.calendar,
      eventSourceFailure() { document.querySelector("[data-calendar-error]").hidden = false; },
      eventDidMount(info) { info.el.title = info.event.extendedProps.kind + ", " + info.event.title; },
    });
    calendar.render();
  });
})();
