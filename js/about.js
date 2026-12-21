// Ждем, пока загрузится всё (включая тяжелую картинку)
const markLoaded = () => document.body.classList.add('is-loaded');
if (document.readyState === 'complete') markLoaded();
else window.addEventListener('load', markLoaded, { once: true });
