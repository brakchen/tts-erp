package tray

type Status struct {
	ClientVersion, UpdateMessage, LastCheck string
	State, ActiveSession, SyncError         string
	Paused                                  bool
}

func (s Status) Label() string {
	switch {
	case s.State == "retrying" && s.SyncError != "":
		return s.SyncError
	case s.ActiveSession != "":
		return "远控中"
	case s.State == "":
		return "服务未连接"
	case s.Paused:
		return "已暂停"
	case s.State == "connected":
		return "已连接"
	case s.State == "retrying":
		return "同步重试中"
	default:
		return "需要处理"
	}
}
