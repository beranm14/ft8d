"use strict";

const termHelp = (id) => {
  const tips = {
    decode: "Decode · One readable FT8 message, including repeats",
    qso: "QSO · A two-way contact",
    snr: "SNR · Signal relative to noise. Higher is stronger",
    limit: "Decode limit · Weakest signal the model expects to be readable",
    kp: "Kp · Magnetic disturbance from 0 to 9",
    sfi: "Solar flux · Higher values often favour higher frequencies",
    muf: "MUF · Highest usable frequency for a given path",
    grey: "Grey line · Twilight around sunrise and sunset",
    psk: "PSK Reporter · Other stations reporting your signal",
    voacap: "VOACAP · Model of radio travel through the ionosphere",
    band: "Band · A frequency range such as 20 m",
  };
  return `<a class="term-help" href="help.html#${id}" target="_blank" rel="noopener" title="${tips[id]}" aria-label="${tips[id]} (glossary, new tab)">?</a>`;
};
