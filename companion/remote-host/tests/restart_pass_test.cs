// 重启接力的规矩（../restart_pass.cs）：不要 Windows，`companion/remote-host/tests/run.sh` 在 Docker 里跑。
using Pearnly;

int failed = 0;
void Is(string what, bool ok) { Console.WriteLine((ok ? "通过  " : "不通过 ") + what); if (!ok) failed++; }
string dir = Directory.CreateTempSubdirectory().FullName, pin = "strong-one-time-pin";
var now = new DateTime(2026, 12, 27, 10, 0, 0, DateTimeKind.Utc);
RestartPass? Take(int minutes = 1, long uptime = 60_000) => RestartPass.Take(dir, now.AddMinutes(minutes), uptime);

Is("没有手机点过重启：什么都不开", Take() is null);
Is("弱密码（上游的 6 位数）不留条", !RestartPass.Leave(dir, "123456", now) && Take() is null);

RestartPass.Leave(dir, pin, now);
var pass = Take();
Is("手机点的重启：开机后用同一份密码开一次", pass?.Pin == pin);
Is("条读一次就没了：服务再起、再重启都开不了", !File.Exists(RestartPass.PathIn(dir)) && Take() is null);
Is("还没人连上：等着", pass!.Over(5 * 60_000) is null);
Is("别的手机拿错密码来试，断开了不算用过", pass.Over(5 * 60_000, gone: true) is null);
pass.Connected();
Is("这部手机连着时不关", pass.Over(6 * 60_000) is null);
Is("这部手机断开：用过了，作废", pass.Over(7 * 60_000, gone: true) == "used");

RestartPass.Leave(dir, pin, now);
pass = Take();
pass!.Connected();
Is("到 15 分钟，连着也关", pass.Over(14 * 60_000) is null && pass.Over(15 * 60_000) == "expired");

RestartPass.Leave(dir, pin, now);
Is("过了 15 分钟才开机：不开，条也删掉", Take(minutes: 16) is null && !File.Exists(RestartPass.PathIn(dir)));
RestartPass.Leave(dir, pin, now);
Is("没有真的重启（开机很久了，服务自己又起来）：不开", Take(uptime: 20 * 60_000) is null);
RestartPass.Leave(dir, pin, now.AddDays(3));
Is("时钟被往回拨、条的期限比 15 分钟还长：不开", Take() is null);
File.WriteAllText(RestartPass.PathIn(dir), "{\"Pin\":null");
Is("条坏了：不开", Take() is null);
File.WriteAllText(RestartPass.PathIn(dir), "{\"Pin\":\"short\",\"UntilUtc\":\"2026-12-27T10:14:00Z\"}");
Is("条里是弱密码：不开", Take() is null);
RestartPass.Leave(dir, pin, now);
RestartPass.Drop(dir);
Is("重启没被 Windows 收下：条收回", Take() is null);

void Age(int seconds) => File.SetLastWriteTimeUtc(RestartPass.PathIn(dir), now.AddSeconds(-seconds));
Is("没留过条：没有东西要收", !RestartPass.DropStale(dir, now));
RestartPass.Leave(dir, pin, now);
Age(RestartPass.StaleSeconds);
Is("正在关机（两分钟以内）：条留着", !RestartPass.DropStale(dir, now) && File.Exists(RestartPass.PathIn(dir)));
Age(RestartPass.StaleSeconds + 1);
Is("过了两分钟还没关：重启被人取消了，条收回", RestartPass.DropStale(dir, now) && Take() is null);
RestartPass.Leave(dir, pin, now);
Age(-60);
Is("条的时间在以后（时钟被改过）：收回", RestartPass.DropStale(dir, now) && Take() is null);
KeyChordTest.Run(Is);
ScreenSizeTest.Run(Is);
return failed;
