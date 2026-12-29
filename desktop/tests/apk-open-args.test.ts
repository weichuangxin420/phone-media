import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { findApkPathInArgv, getInstallPackageKind } from "../src/electron/apk-open-args.ts";

test("findApkPathInArgv: 取第一个 .apk 参数并跳过可执行文件与开关", () => {
  const result = findApkPathInArgv(
    ["/Applications/Phone Media.app/Contents/MacOS/Phone Media", "--flag", "/tmp/app.apk"],
    "/tmp/work",
  );
  assert.equal(result, path.normalize("/tmp/app.apk"));
});

test("findApkPathInArgv: 相对路径按工作目录解析", () => {
  const result = findApkPathInArgv(["phone-media", "build/demo.APK"], "/tmp/work");
  assert.equal(result, path.resolve("/tmp/work", "build/demo.APK"));
});

test("findApkPathInArgv: 识别 .hap 与鸿蒙 .app", () => {
  assert.equal(findApkPathInArgv(["phone-media", "/tmp/demo.hap"], "/tmp"), path.normalize("/tmp/demo.hap"));
  assert.equal(findApkPathInArgv(["phone-media", "pkg/demo.APP"], "/tmp/work"), path.resolve("/tmp/work", "pkg/demo.APP"));
  assert.equal(getInstallPackageKind("/tmp/demo.apk"), "android");
  assert.equal(getInstallPackageKind("/tmp/demo.hap"), "harmony");
  assert.equal(getInstallPackageKind("/tmp/demo.app"), "harmony");
  assert.equal(getInstallPackageKind("/tmp/demo.txt"), null);
});

test("findApkPathInArgv: 没有安装包参数返回 null", () => {
  assert.equal(findApkPathInArgv(["phone-media", "--self-check"], "/tmp"), null);
  assert.equal(findApkPathInArgv(["phone-media"], "/tmp"), null);
});

test("findApkPathInArgv: 以 - 开头的参数按开关跳过", () => {
  assert.equal(findApkPathInArgv(["phone-media", "-weird.apk"], "/tmp"), null);
  assert.equal(findApkPathInArgv(["phone-media", "-weird.hap"], "/tmp"), null);
});
