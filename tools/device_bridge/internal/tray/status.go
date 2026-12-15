package tray

type Status struct {
	State, ActiveSession string
	Paused               bool
}

func (s Status) Label() string {
	switch {
	case s.ActiveSession != "":
		return "远控中"
	case s.State == "":
		return "服务未连接"
	case s.Paused:
		return "已暂停"
	case s.State == "connected":
		return "已连接"
	case s.State == "retrying":
		return "网络重试中"
	default:
		return "需要处理"
	}
}
func trusted(origin string) bool { return origin == "about:blank" }
