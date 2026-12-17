const app = getApp();

function request(path, options = {}) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${app.globalData.apiBase}${path}`,
      method: options.method || "GET",
      data: options.data || {},
      header: {
        "content-type": "application/json",
        Cookie: app.globalData.cookie || "",
        "X-CSRF-Token": app.globalData.user?.csrf || ""
      },
      success(res) {
        app.setCookie(res.cookies);
        if (res.statusCode === 401) {
          app.logout();
          if (path !== "/api/login") wx.reLaunch({ url: "/pages/login/login" });
          reject(new Error("unauthorized"));
          return;
        }
        if (res.statusCode < 200 || res.statusCode >= 300) {
          reject(new Error(res.data?.error || "请求失败"));
          return;
        }
        resolve(res.data);
      },
      fail: reject
    });
  });
}

function transferFile(path, file) {
  return new Promise((resolve, reject) => {
    const options = {
      url: app.globalData.apiBase + path,
      header: { Cookie: app.globalData.cookie, "X-CSRF-Token": app.globalData.user?.csrf || "" },
      success(res) {
        app.setCookie(res.cookies);
        if (res.statusCode === 401) {
          app.logout();
          wx.reLaunch({ url: "/pages/login/login" });
          return reject(new Error("请重新登录"));
        }
        if (!file) {
          if (res.statusCode === 200) return resolve(res.tempFilePath);
          return reject(new Error("下载失败，请稍后重试"));
        }
        let body;
        try { body = JSON.parse(res.data); }
        catch { return reject(new Error("上传失败，请检查文件大小及格式")); }
        if (res.statusCode !== 200) return reject(new Error(body.error || "导入失败"));
        resolve(body);
      },
      fail: () => reject(new Error("文件传输失败，请检查网络"))
    };
    if (file) {
      wx.uploadFile({ ...options, name: "file", filePath: file.path,
        formData: { format: file.name.split(".").pop().toLowerCase() } });
    } else {
      wx.downloadFile(options);
    }
  });
}

module.exports = { request, transferFile };
