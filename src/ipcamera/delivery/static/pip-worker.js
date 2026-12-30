/* Static Multi-PiP canvas refresh ticker (avoids blob: workers under strict CSP). */
const tickerId = setInterval(() => postMessage(0), 66);
onmessage = () => clearInterval(tickerId);
