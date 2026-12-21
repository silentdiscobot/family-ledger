const image = document.querySelector("#captchaImage");
document.querySelector(".captcha-btn")?.addEventListener("click", () => {
  image.src = "/captcha.svg?t=" + Date.now();
});
