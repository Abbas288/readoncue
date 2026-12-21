const audio = document.querySelector("#audio");
const player = document.querySelector(".player");
const source = document.querySelector("#source");
const list = document.querySelector("#samples");
const choices = Array.from(list.querySelectorAll("button"));
let language = choices[0].value;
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
  const sample = samples[language];
  const playing = !audio.paused && !audio.ended;
  const position = audio.ended ? 0 : audio.currentTime;
  const duration = Number.isFinite(audio.duration) ? audio.duration : sample.duration;
  const label = playing ? "Pause" : position > 0 ? "Resume" : "Play";
  const seconds = Math.min(Math.round(duration), Math.ceil(duration - position));

  player.dataset.state = playing ? "playing" : position > 0 ? "paused" : "idle";
  play.title = label + " voice sample";
  play.setAttribute("aria-label", play.title);
  stop.disabled = !playing && position === 0;
  time.textContent = "0:" + String(Math.max(0, seconds)).padStart(2, "0");
  progress.setAttribute("stroke-dasharray", (position / duration * 100 || 0) + " 100");

  const lines = document.getElementById(language).children;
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

function chooseSample(choice) {
  if (choice.value === language) return;
  const resume = !audio.paused;
  audio.pause();
  language = choice.value;
  audio.src = choice.dataset.audio;
  notice.textContent = "";
  for (const button of choices) {
    button.setAttribute("aria-pressed", String(button === choice));
    document.getElementById(button.value).hidden = button !== choice;
  }
  document.querySelector("#filename").textContent = samples[language].title;
  render();
  if (resume) startSample();
}

// Match the desktop source arrow. Touch and keyboard users can open the
// choices without cycling away from their current sample.
const sources = document.querySelector(".sources");
let hoverTimer;
function showSamples(open) {
  clearTimeout(hoverTimer);
  source.setAttribute("aria-expanded", String(open));
  list.hidden = !open;
}

sources.addEventListener("pointerenter", event => {
  if (event.pointerType === "mouse") hoverTimer = setTimeout(() => showSamples(true), 220);
});
sources.addEventListener("pointerleave", event => {
  if (event.pointerType === "mouse" && !list.contains(document.activeElement)) showSamples(false);
});
source.addEventListener("click", event => {
  if (event.pointerType === "mouse" && event.detail) {
    chooseSample(choices.find(button => button.value !== language));
    showSamples(true);
  } else {
    showSamples(list.hidden);
  }
});
for (const choice of choices) {
  choice.addEventListener("click", () => {
    chooseSample(choice);
    showSamples(false);
    source.focus({ preventScroll: true });
  });
}
sources.addEventListener("keydown", event => {
  if (event.key === "Escape" && !list.hidden) {
    showSamples(false);
    source.focus({ preventScroll: true });
  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    showSamples(true);
    const step = event.key === "ArrowDown" ? 1 : -1;
    const current = choices.indexOf(document.activeElement);
    const next = current === -1 ? (step === 1 ? 0 : choices.length - 1) : current + step;
    choices[(next + choices.length) % choices.length].focus({ preventScroll: true });
  }
});
document.addEventListener("pointerdown", event => {
  if (!sources.contains(event.target)) showSamples(false);
});
sources.addEventListener("focusout", event => {
  if (!sources.contains(event.relatedTarget)) showSamples(false);
});

for (const event of ["play", "pause", "ended", "timeupdate", "loadedmetadata"]) {
  audio.addEventListener(event, render);
}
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
