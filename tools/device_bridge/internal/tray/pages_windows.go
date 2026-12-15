package tray

type model struct{}

func (p *panel) buildPages()  {}
func (p *panel) start()       {}
func (p *panel) tick()        {}
func (p *panel) reply([]byte) {}
func (p *panel) event(key string, code int) {
	if code == 0 && len(key) > 3 && key[len(key)-3:] == "Tab" {
		p.show(key[:len(key)-3])
	}
}
