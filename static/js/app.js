const esc = (value) => String(value ?? "—").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
}[char]));
const statusClass = (value) => `state-${String(value ?? "unknown").toLowerCase().replaceAll("_", "-")}`;

function renderList(items, render, empty = "No live records.") {
  return items.length ? items.map(render).join("") : `<p class="muted">${empty}</p>`;
}

function renderDashboard(snapshot) {
  const { status, rooms, bookings, cleaning_jobs: cleaning, repair_jobs: repairs,
    messages, inspections, activity } = snapshot;
  const waiting = snapshot.waiting_bookings || bookings.filter((booking) =>
    !booking.assigned_room &&
    !["checked_out", "completed", "cancelled", "lost"].includes(booking.status));
  const occupied = rooms.filter((room) => room.occupancy_status === "occupied").length;
  const clean = rooms.filter((room) => room.cleanliness_status === "clean").length;
  const activeCleaning = cleaning.filter((job) => job.status === "in_progress");
  const workingCleaners = new Set(activeCleaning
    .map((job) => job.assigned_to).filter(Boolean)).size;
  const workingTech = repairs.filter((job) => job.status === "in_progress").length;

  document.querySelector("#api-status").textContent = status.api_connected ? "API connected" : "API unavailable";
  document.querySelector("#api-status").className = `status-badge ${status.api_connected ? "connected" : "failed"}`;
  document.querySelector("#sim-status").textContent = status.simulation_active ? "Simulation active" : "Simulation paused";
  document.querySelector("#sim-status").className = `status-badge ${status.simulation_active ? "connected" : "warning"}`;
  document.querySelector("#hotel-time").textContent = esc(status.hotel_time);
  document.querySelector("#occupied").textContent = occupied;
  document.querySelector("#vacant").textContent = rooms.length - occupied;
  document.querySelector("#clean").textContent = clean;
  document.querySelector("#dirty").textContent = rooms.length - clean;
  document.querySelector("#cleaning-count").textContent = cleaning.filter((job) => job.status === "pending").length;
  document.querySelector("#cleaning-active").textContent = activeCleaning.length;
  document.querySelector("#repair-count").textContent = repairs.filter((job) => job.status === "pending").length;
  document.querySelector("#hold-count").textContent = inspections.filter((hold) => hold.status === "pending").length;
  document.querySelector("#waiting-count").textContent = waiting.length;
  document.querySelector("#last-sync").textContent = new Date().toLocaleTimeString();
  document.querySelector("#health").textContent = status.data_stale
    ? "Live day finished; cached records shown"
    : (status.api_connected && status.simulation_active ? "Healthy" : "Needs attention");
  document.querySelector("#connection-info").textContent =
    `Last API success: ${status.connection.last_successful || "unknown"} · ` +
    `Last error: ${status.connection.last_error_message || "none"}`;
  document.querySelector("#booking-count").textContent = `${bookings.length} records`;
  document.querySelector("#waiting-summary").textContent =
    waiting.length ? `${waiting.length} need assignment` : "No active guest is waiting";
  document.querySelector("#message-count").textContent = `${messages.filter((m) => m.status === "pending").length} pending`;
  document.querySelector("#cleaner-status").textContent = `Cleaners working: ${workingCleaners}/2`;
  document.querySelector("#technician-status").textContent = `Technician working: ${workingTech}/1`;

  const floors = [1, 2, 3, 4].map((floor) => `
    <div class="floor"><h3>Floor ${floor}</h3>${rooms.filter((room) => room.floor === floor).map((room) => `
      <div class="room-card ${statusClass(room.cleanliness_status)} ${statusClass(room.occupancy_status)}">
        <div class="room-title"><strong>Room ${esc(room.id)}</strong><span>${esc(room.room_type)}</span></div>
        <div class="room-meta">${esc(room.occupancy_status)} · ${esc(room.cleanliness_status)} · ${esc(room.maintenance_status)}</div>
        <div class="muted">Guest: ${esc(room.current_guest_id || "none")}</div>
          ${room.cleaning_status === "in_progress"
            ? '<span class="room-work cleaning-work">Cleaning in progress · Cleaner ' + esc(room.cleaner_assigned) + '</span>'
            : room.cleaning_status === "pending"
              ? '<span class="room-work pending-work">Cleaning queued</span>' : ""}
        ${room.inspection_hold ? '<span class="tag warning">inspection hold</span>' : ""}
      </div>`).join("")}</div>`).join("");
  document.querySelector("#rooms").innerHTML = floors;

  document.querySelector("#bookings").innerHTML = renderList(bookings, (booking) => `
    <div class="record"><strong>${esc(booking.guest_name)}</strong><span>${esc(booking.status)}</span>
      <small>Arrival ${esc(booking.arrival_time)} · Room ${esc(booking.assigned_room)} · ${esc(booking.room_type)}${booking.accessibility_required ? " · step-free" : ""}</small>
      <small>${esc(booking.special_requests || "No comment")}</small></div>`);
  document.querySelector("#waiting").innerHTML = renderList(waiting, (booking) => `
    <div class="record record-warning">
      <strong>${esc(booking.guest_name || booking.id)}</strong>
      <span class="state-warning">WAITING FOR ROOM</span>
      <small>Booking ${esc(booking.id)} · ${esc(booking.room_type)} · arrival ${esc(booking.arrival_time || "received")}</small>
      <small>${esc(booking.special_requests || "No special request")}${booking.accessibility_required ? " · step-free" : ""}</small>
    </div>`, "No active guests are waiting for room assignment.");
  document.querySelector("#cleaning").innerHTML = renderList(cleaning, (job) => `
    <div class="record ${job.status === "in_progress" ? "record-active" : ""}">
      <strong>Room ${esc(job.room_id)}</strong><span class="${statusClass(job.status)}">${job.status === "in_progress" ? "CLEANING NOW" : esc(job.status)}</span>
      <small>Cleaner ${esc(job.assigned_to || "waiting for availability")} · deadline ${esc(job.deadline)}</small></div>`);
  document.querySelector("#repairs").innerHTML = renderList(repairs, (job) => `
    <div class="record"><strong>Room ${esc(job.room_id)}</strong><span class="${statusClass(job.status)}">${esc(job.status)}</span>
      <small>Requested by ${esc(job.requester_name || "Hotel operations")} · requested ${esc(job.created_at)}</small>
      <small>Assigned ${esc(job.started_at || "not assigned")} · Technician ${esc(job.assigned_to || "waiting for technician")}</small>
      <small>${esc(job.description || "Maintenance request")} · deadline ${esc(job.deadline)}</small></div>`);
  document.querySelector("#inspections").innerHTML = renderList(inspections, (hold) => `
    <div class="record"><strong>Room ${esc(hold.room_id)}</strong><span class="${statusClass(hold.status)}">${esc(hold.status)}</span>
      <small>Deadline ${esc(hold.deadline)} · replacements ${esc(hold.guest_rooms)}</small></div>`);
  document.querySelector("#messages").innerHTML = renderList(messages, (message) => `
    <div class="record"><strong>${esc(message.message_id)}</strong><span class="${statusClass(message.status)}">${esc(message.status)}${message.escalate ? " · ESCALATED" : ""}</span>
      <small>Guest: ${esc(message.text || message.content)}</small>
      <small>Reply: ${esc(message.reply_text || "Pending automatic reply")}</small>
      <small>Topics: ${esc(message.reply_topics || "—")} · Reply time: ${esc(message.replied_at)} · API: ${esc(message.api_result || "pending")}</small></div>`);
  document.querySelector("#activity").innerHTML = renderList(activity, (entry) => `
    <div class="activity-entry"><time>${esc(entry.timestamp)}</time><strong>${esc(entry.status)}</strong>
      <span>${esc(entry.action)}</span><small>${esc(JSON.stringify(entry.details || {}))}</small></div>`);
}

async function refresh() {
  try {
    const response = await fetch("/api/dashboard", { cache: "no-store" });
    const snapshot = await response.json();
    if (response.ok) renderDashboard(snapshot);
    else document.querySelector("#health").textContent = snapshot.error || "Live API unavailable";
  } catch (error) {
    document.querySelector("#health").textContent = `Dashboard error: ${error.message}`;
  }
}

refresh();
setInterval(refresh, 2000);
