const audio = document.querySelector("#audio");
const language = document.querySelector("#language");
const play = document.querySelector("#play");
const stop = document.querySelector("#stop");
const time = document.querySelector("#time");
const progress = document.querySelector("#progress");
const notice = document.querySelector("#notice");
const video = document.querySelector("video");

const samples = {
  en: { title: "Morning notes.txt", duration: 7.1, secondSentence: 2.755 },
  sv: { title: "Morgonanteckningar.txt", duration: 9.81, secondSentence: 4.027 }
};

function render() {
  const sample = samples[language.value];
  const playing = !audio.paused && !audio.ended;
  const position = audio.ended ? 0 : audio.currentTime;
  const duration = Number.isFinite(audio.duration) ? audio.duration : sample.duration;
  const label = playing ? "Pause" : position > 0 ? "Resume" : "Play";
  const seconds = Math.min(Math.round(duration), Math.ceil(duration - position));

  play.classList.toggle("playing", playing);
  play.title = label + " voice sample";
  play.setAttribute("aria-label", play.title);
  stop.disabled = !playing && position === 0;
  time.textContent = "0:" + String(Math.max(0, seconds)).padStart(2, "0");
  progress.setAttribute("stroke-dasharray", (position / duration * 100 || 0) + " 100");

  const lines = document.getElementById(language.value).children;
  lines[0].classList.toggle("marked", position < sample.secondSentence);
  lines[1].classList.toggle("marked", position >= sample.secondSentence);
}

function startSample() {
  notice.textContent = "";
  audio.play().catch(error => {
    if (error.name !== "AbortError") {
      notice.textContent = "Couldn’t play the sample. Try again or watch the demo.";
    }
  });
}

function resetSample() {
  audio.pause();
  audio.currentTime = 0;
  render();
}

play.addEventListener("click", () => audio.paused ? startSample() : audio.pause());
stop.addEventListener("click", () => {
  resetSample();
  play.focus({ preventScroll: true });
});

language.addEventListener("change", () => {
  const resume = !audio.paused;
  audio.pause();
  const code = language.value;
  audio.src = language.selectedOptions[0].dataset.audio;
  notice.textContent = "";
  for (const id of Object.keys(samples)) {
    document.getElementById(id).hidden = id !== code;
  }
  document.querySelector("#filename").textContent = samples[code].title;
  render();
  if (resume) startSample();
});

for (const event of ["play", "pause", "ended", "timeupdate", "loadedmetadata"]) {
  audio.addEventListener(event, render);
}
language.value = "en";
render();

// Keep links usable when JavaScript or native dialogs are unavailable.
for (const link of document.querySelectorAll("[data-dialog]")) {
  const dialog = document.getElementById(link.dataset.dialog);
  if (!dialog.showModal) continue;
  link.setAttribute("aria-haspopup", "dialog");
  link.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    audio.pause();
    dialog.showModal();
    if (dialog.id === "demo") {
      if (!video.src || video.error) {
        document.querySelector("#video-error").hidden = true;
        video.src = link.href;
      }
      video.play().catch(() => { video.controls = true; });
    }
  });
  dialog.addEventListener("click", event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
}

// Wait for a finite duration before WebKit draws its native time display.
video.addEventListener("loadedmetadata", () => { video.controls = true; });
video.addEventListener("error", () => {
  document.querySelector("#video-error").hidden = false;
});
const demo = document.querySelector("#demo");
document.querySelector("#video-error a").addEventListener("click", () => demo.close());
demo.addEventListener("close", () => {
  video.pause();
  video.currentTime = 0;
});
