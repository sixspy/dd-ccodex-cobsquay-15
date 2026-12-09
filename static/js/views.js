/* global Vue */
(function () {
  const { defineComponent } = Vue;

  const LoginView = defineComponent({
    name: "LoginView",
    props: ["api"],
    emits: ["login", "toast"],
    data() {
      return {
        username: "quay01",
        password: "quay01",
        loading: false,
        health: null,
      };
    },
    mounted() {
      this.api.health().then((h) => (this.health = h)).catch(() => {});
    },
    methods: {
      async submit() {
        this.loading = true;
        try {
          const user = await this.api.login(this.username, this.password);
          this.$emit("login", user);
        } catch (e) {
          this.$emit("toast", e.message || "登录失败");
        } finally {
          this.loading = false;
        }
      },
    },
    template: `
    <section class="panel login-panel">
      <h1>码头值班登录</h1>
      <p class="muted">账号 quay01 / quay01 · COBS/SLIP 填充帧遥测</p>
      <form class="form-grid" @submit.prevent="submit">
        <label>值班账号<input v-model="username" autocomplete="username" /></label>
        <label>口令<input v-model="password" type="password" autocomplete="current-password" /></label>
        <button class="primary" :disabled="loading">{{ loading ? '校验中…' : '进入控制台' }}</button>
      </form>
      <p class="footnote" v-if="health">服务状态 {{ health.status }} · 库 {{ health.db }}</p>
    </section>`,
  });

  const FeedView = defineComponent({
    name: "FeedView",
    props: ["api"],
    emits: ["toast"],
    data() {
      return {
        berths: [],
        feeds: [],
        form: { berth_id: 1, hoist_label: "HOIST-01", payload: "QCARGO-吊具姿态|北岸|序列001" },
        lastResult: null,
      };
    },
    async mounted() {
      await this.refresh();
    },
    methods: {
      async refresh() {
        try {
          const b = await this.api.berths();
          this.berths = b.items || [];
          if (this.berths.length && !this.form.berth_id) {
            this.form.berth_id = this.berths[0].id;
          }
          const f = await this.api.feeds();
          this.feeds = f.items || [];
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
      async submitFeed() {
        try {
          const res = await this.api.feed({
            berth_id: Number(this.form.berth_id),
            hoist_label: this.form.hoist_label,
            payload: this.form.payload,
          });
          this.lastResult = res;
          this.$emit("toast", res.ok ? "投喂成功，已生成 SLIP 帧" : "投喂失败");
          await this.refresh();
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
    },
    computed: {
      helpHtml() {
        return window.CobsquayHelp ? window.CobsquayHelp.renderHelp("feed") : "";
      },
    },
    template: `
    <section class="split">
      <div class="panel">
        <h2>吊次遥测投喂</h2>
        <p class="muted">明文载荷经 COBS 再 SLIP 封帧，供沙箱试解与正式升册。</p>
        <form class="form-grid" @submit.prevent="submitFeed">
          <label>泊位
            <select v-model="form.berth_id">
              <option v-for="b in berths" :key="b.id" :value="b.id">{{ b.code }} · {{ b.name }}</option>
            </select>
          </label>
          <label>吊具标号<input v-model="form.hoist_label" /></label>
          <label>载荷文本<textarea v-model="form.payload" rows="4"></textarea></label>
          <button class="primary">生成填充帧并入库</button>
        </form>
        <div v-if="lastResult && lastResult.ok" class="result-card">
          <h3>最近帧摘要</h3>
          <p>feed #{{ lastResult.feed_id }} · 长 {{ lastResult.stuffed_len }} 字节</p>
          <pre class="hex">{{ lastResult.stuffed_hex }}</pre>
        </div>
        <div v-html="helpHtml"></div>
      </div>
      <div class="panel table-panel">
        <h3>近期投喂</h3>
        <table>
          <thead><tr><th>ID</th><th>泊位</th><th>吊具</th><th>预览</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="row in feeds" :key="row.id">
              <td>{{ row.id }}</td><td>{{ row.berth_code }}</td><td>{{ row.hoist_label }}</td>
              <td class="mono">{{ row.payload_preview }}</td><td>{{ row.created_at }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>`,
  });

  const SandboxView = defineComponent({
    name: "SandboxView",
    props: ["api"],
    emits: ["toast"],
    data() {
      return {
        feeds: [],
        frameHex: "",
        feedId: null,
        result: null,
        cuts: [],
        cut15: null,
      };
    },
    async mounted() {
      try {
        const f = await this.api.feeds();
        this.feeds = f.items || [];
        if (this.feeds[0]) {
          this.feedId = this.feeds[0].id;
          this.frameHex = this.feeds[0].stuffed_hex;
        }
        const c = await this.api.cuts();
        this.cuts = c.items || [];
      } catch (e) {
        this.$emit("toast", e.message);
      }
    },
    methods: {
      pickFeed(id) {
        const row = this.feeds.find((x) => x.id === id);
        if (row) this.frameHex = row.stuffed_hex;
      },
      async runDecode() {
        try {
          this.result = await this.api.sandbox({ frame_hex: this.frameHex, feed_id: this.feedId });
          this.$emit("toast", this.result.decode_ok ? "沙箱试解通过" : "试解失败，见详情");
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
      async probeCut(id) {
        if (id === 15) {
          try {
            const r = await this.api.cutProbe(15, {
              sample_id: "QY-MIX-READ-15",
              frame_hex: this.frameHex,
              stress: { rounds: 12, workers: 4, budget_ms: 5000 },
            });
            this.cut15 = r;
            this.$emit(
              "toast",
              r.pass ? "刀15 通过：廊册分列、三表面同源、压测零失败" : "刀15 未过，见核验卡"
            );
          } catch (e) {
            this.$emit("toast", e.message);
          }
          return;
        }
        try {
          const r = await this.api.cutProbe(id, { frame_hex: this.frameHex });
          this.$emit("toast", "刀" + id + " → " + r.status);
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
    },
    template: `
    <section class="panel">
      <h2>填充帧沙箱</h2>
      <p class="muted">在此试解 SLIP+COBS，不写正式吊次册；刀15（QY-MIX-READ-15 混读禁假绿）已落地核验，其余刀次仍返回 pending。</p>
      <div class="sandbox-grid">
        <label>关联投喂
          <select v-model="feedId" @change="pickFeed(Number(feedId))">
            <option v-for="f in feeds" :key="f.id" :value="f.id">#{{ f.id }} {{ f.hoist_label }}</option>
          </select>
        </label>
        <label>帧十六进制<textarea v-model="frameHex" rows="6" class="mono"></textarea></label>
        <button class="primary" @click="runDecode">试解帧</button>
      </div>
      <div v-if="result" class="result-card" :class="{ ok: result.decode_ok, bad: !result.decode_ok }">
        <h3>试解结果</h3>
        <p>通过：{{ result.decode_ok ? '是' : '否' }}</p>
        <p v-if="result.slip_error">SLIP：{{ result.slip_error }}</p>
        <p v-if="result.cobs_error">COBS：{{ result.cobs_error }}</p>
        <p v-if="result.roundtrip">往返载荷 {{ result.roundtrip.payload_hex }}</p>
      </div>
      <div class="cuts-grid">
        <button v-for="c in cuts" :key="c.cut_id" class="ghost" @click="probeCut(c.cut_id)">
          刀{{ c.cut_id }} {{ c.title }}
        </button>
      </div>
      <div v-if="cut15" class="result-card mix-report" :class="{ ok: cut15.pass, bad: !cut15.pass }">
        <h3>刀15 · QY-MIX-READ-15 核验 → {{ cut15.status }}</h3>
        <p>口径 {{ cut15.caliber_label }} · 三表面同源一致：{{ cut15.three_surface_consistent ? "是" : "否" }} · 读廊正式册增量 {{ cut15.ledger_delta_from_refuse }}</p>
        <p v-if="cut15.frame_check">带入帧 <span class="mono">{{ cut15.frame_check.frame_hex }}</span> → {{ cut15.frame_check.route }}（valid={{ cut15.frame_check.valid }}）</p>
        <p v-if="cut15.stress">廊册对读压测：{{ cut15.stress.cross_reads }} 次 · 失败 {{ cut15.stress.failures }} · {{ cut15.stress.elapsed_ms }}ms / 预算 {{ cut15.stress.budget_ms }}ms · <b :class="cut15.stress.pass ? 'text-ok' : 'text-bad'">{{ cut15.stress.pass ? "达标" : "未达标" }}</b></p>
        <div class="mix-check-pills">
          <span v-for="ch in cut15.checks" :key="ch.id" class="pill" :class="ch.pass ? 'ok' : 'bad'">{{ ch.pass ? "✓" : "✗" }} {{ ch.name }}</span>
        </div>
      </div>
    </section>`,
  });

  const FormalView = defineComponent({
    name: "FormalView",
    props: ["api"],
    emits: ["toast"],
    data() {
      return { items: [], feedId: "", versionId: 1 };
    },
    async mounted() {
      await this.load();
    },
    methods: {
      async load() {
        try {
          const res = await this.api.formalList();
          this.items = res.items || [];
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
      async commit() {
        try {
          const res = await this.api.formalCommit({
            feed_id: Number(this.feedId),
            frame_version_id: Number(this.versionId),
          });
          this.$emit("toast", res.ok ? "已写入正式册 序" + res.sequence_no : res.error || "失败");
          await this.load();
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
    },
    template: `
    <section class="panel">
      <h2>正式吊次册</h2>
      <p class="muted">仅 decode 通过且版本已登记之投喂可升册；拒帧廊废帧不得入账为正式吊次。</p>
      <mix-read-card :api="api" @toast="$emit('toast', $event)"></mix-read-card>
      <div class="inline-form">
        <label>投喂 ID<input v-model="feedId" /></label>
        <label>帧版本<input v-model="versionId" type="number" min="1" /></label>
        <button class="primary" @click="commit">确认升册</button>
        <button class="ghost" @click="load">刷新</button>
      </div>
      <table>
        <thead><tr><th>序</th><th>泊位</th><th>吊具</th><th>版本</th><th>载荷</th><th>时间</th></tr></thead>
        <tbody>
          <tr v-for="row in items" :key="row.id">
            <td>{{ row.sequence_no }}</td>
            <td>{{ row.berth_code }}</td>
            <td>{{ row.hoist_label }}</td>
            <td>{{ row.version_label }}</td>
            <td class="mono">{{ row.payload_hex }}</td>
            <td>{{ row.committed_at }}</td>
          </tr>
        </tbody>
      </table>
    </section>`,
  });

  const RefuseView = defineComponent({
    name: "RefuseView",
    props: ["api"],
    emits: ["toast"],
    data() {
      return { items: [], summary: {}, probeHex: "c0c0" };
    },
    async mounted() {
      await this.reload();
    },
    methods: {
      async reload() {
        try {
          const res = await this.api.refuseList();
          this.items = res.items || [];
          this.summary = res.summary || {};
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
      async probe() {
        try {
          await this.api.refuseProbe({ frame_hex: this.probeHex, source: "ui" });
          this.$emit("toast", "已探测帧");
          await this.reload();
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
    },
    template: `
    <section class="panel">
      <h2>拒帧廊</h2>
      <p class="muted">展示被拒帧与原因，禁止与正式册混读假绿。</p>
      <p>累计 {{ summary.total || 0 }} 条</p>
      <mix-read-card :api="api" @toast="$emit('toast', $event)"></mix-read-card>
      <div class="inline-form">
        <input v-model="probeHex" class="mono wide" />
        <button @click="probe">探测并登记</button>
      </div>
      <table>
        <thead><tr><th>来源</th><th>原因</th><th>说明</th><th>帧</th></tr></thead>
        <tbody>
          <tr v-for="row in items" :key="row.id">
            <td>{{ row.source }}</td>
            <td><span class="pill bad">{{ row.display_status }}</span></td>
            <td>{{ row.reason_text }}</td>
            <td class="mono small">{{ row.frame_hex }}</td>
          </tr>
        </tbody>
      </table>
    </section>`,
  });

  const LinePerfView = defineComponent({
    name: "LinePerfView",
    props: ["api"],
    emits: ["toast"],
    data() {
      return {
        board: { samples: [], aggregate: {} },
        form: { berth_id: 1, bps: 110000, budget_bps: 128000 },
        berths: [],
      };
    },
    async mounted() {
      try {
        const b = await this.api.berths();
        this.berths = b.items || [];
      } catch (e) {
        /* ignore */
      }
      await this.refresh();
    },
    methods: {
      async refresh() {
        try {
          this.board = await this.api.lineBoard();
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
      async sample() {
        try {
          await this.api.lineSample({
            berth_id: Number(this.form.berth_id),
            bps: Number(this.form.bps),
            budget_bps: Number(this.form.budget_bps),
          });
          this.$emit("toast", "已记录线速采样");
          await this.refresh();
        } catch (e) {
          this.$emit("toast", e.message);
        }
      },
    },
    template: `
    <section class="panel">
      <h2>线速稳定板</h2>
      <p class="muted">对比预算线速与实测，越阈不得标齐套绿；齐套灯与廊册分读对账同源，混读结果不点灯。</p>
      <mix-read-card :api="api" @toast="$emit('toast', $event)"></mix-read-card>
      <div class="stats">
        <div class="stat">均值 {{ Number(board.aggregate.avg_bps || 0).toFixed(0) }} bps</div>
        <div class="stat">峰值 {{ Number(board.aggregate.peak_bps || 0).toFixed(0) }} bps</div>
        <div class="stat">越阈次数 {{ board.aggregate.over_count || 0 }}</div>
      </div>
      <div class="inline-form">
        <select v-model="form.berth_id">
          <option v-for="b in berths" :key="b.id" :value="b.id">{{ b.code }}</option>
        </select>
        <input v-model="form.bps" type="number" placeholder="实测 bps" />
        <input v-model="form.budget_bps" type="number" placeholder="预算 bps" />
        <button class="primary" @click="sample">录入采样</button>
      </div>
      <table>
        <thead><tr><th>泊位</th><th>实测</th><th>预算</th><th>稳定</th><th>齐套</th><th>时间</th></tr></thead>
        <tbody>
          <tr v-for="s in board.samples" :key="s.id">
            <td>{{ s.berth_code }}</td>
            <td>{{ s.bps }}</td>
            <td>{{ s.budget_bps }}</td>
            <td>{{ s.stable_label }}</td>
            <td><span :class="['pill', s.kit_green && s.stable ? 'ok' : 'warn']">{{ s.kit_label }}</span></td>
            <td>{{ s.sampled_at }}</td>
          </tr>
        </tbody>
      </table>
    </section>`,
  });

  const MixReadCard = defineComponent({
    name: "MixReadCard",
    props: ["api"],
    emits: ["toast"],
    data() {
      return { summary: null, report: null, loading: false, error: "" };
    },
    async mounted() {
      await this.refresh();
    },
    methods: {
      async refresh() {
        try {
          this.summary = await this.api.mixSummary();
          this.error = "";
        } catch (e) {
          this.error = e.message || "同源状态读取失败";
        }
      },
      async runCheck() {
        this.loading = true;
        this.error = "";
        try {
          const r = await this.api.mixProbe({
            sample_id: "QY-MIX-READ-15",
            stress: { rounds: 12, workers: 4, budget_ms: 5000 },
          });
          this.report = r;
          await this.refresh();
          this.$emit(
            "toast",
            r.pass ? "刀15核验通过：廊册分列、三处同源、压测零失败" : "刀15核验存在未过项"
          );
        } catch (e) {
          this.error = e.message || "刀15核验失败";
          this.$emit("toast", this.error);
        } finally {
          this.loading = false;
        }
      },
      fmtMs(v) {
        return Number(v || 0).toFixed(1);
      },
    },
    computed: {
      consistent() {
        return !!(this.summary && this.summary.consistent);
      },
      stressLine() {
        const s = this.report && this.report.stress;
        if (!s) return "";
        return (
          s.cross_reads +
          " 次对读 · 失败 " +
          s.failures +
          " · " +
          this.fmtMs(s.elapsed_ms) +
          "ms / 预算 " +
          s.budget_ms +
          "ms"
        );
      },
    },
    template: `
    <section class="mix-card" :class="consistent ? 'mix-ok' : 'mix-bad'">
      <div class="mix-head">
        <h3>刀15 · QY-MIX-READ-15 拒帧廊混读禁假绿</h3>
        <span class="pill" :class="consistent ? 'ok' : 'bad'">
          {{ summary ? (summary.consistent ? '三处同源一致' : '同源不一致') : '读取中…' }}
        </span>
      </div>
      <p class="muted small">当班口径：<b>{{ summary ? summary.caliber_label : '廊册分列' }}</b>（锁定不改口）。廊内废帧与册内真吊分列而读，混读计数永不点亮齐套。</p>
      <div class="mix-surfaces" v-if="summary">
        <div class="mix-surface">
          <span class="mix-dot" :class="summary.consistent ? 'dot-ok' : 'dot-bad'"></span>
          <div><b>拒帧廊 · 廊册混读面</b>
            <div class="small muted">样本废帧 {{ summary.gallery_waste }} 条（全为解码失败）· 混读并入正式 0</div>
          </div>
        </div>
        <div class="mix-surface">
          <span class="mix-dot" :class="summary.consistent ? 'dot-ok' : 'dot-bad'"></span>
          <div><b>正式吊次册 · 废帧入册面</b>
            <div class="small muted">样本真吊 {{ summary.ledger_real }} 条（账实一致）· 废帧入账 {{ summary.waste_booked }} · 读廊增量 {{ summary.ledger_delta_from_refuse }}</div>
          </div>
        </div>
        <div class="mix-surface">
          <span class="mix-dot" :class="summary.kit_green ? 'dot-ok' : 'dot-warn'"></span>
          <div><b>线速稳定板 · 稳定板误灯面</b>
            <div class="small muted">齐套灯 {{ summary.kit_green ? '绿（线速在预算内 ∩ 对账洁净）' : '非绿' }} · 混读误灯已拦截</div>
          </div>
        </div>
      </div>
      <div class="mix-actions">
        <button class="primary" :disabled="loading" @click="runCheck">{{ loading ? '对读压测中…' : '执行刀15对读核验 + 压测' }}</button>
        <button class="ghost" @click="refresh">刷新同源状态</button>
        <span v-if="report && report.stress" class="mix-stress small" :class="report.stress.pass ? 'text-ok' : 'text-bad'">
          压测：{{ stressLine }} — {{ report.stress.pass ? '达标（零失败且未越预算）' : '未达标' }}
        </span>
      </div>
      <div v-if="error" class="result-card bad">{{ error }}</div>
      <details v-if="report" class="mix-detail">
        <summary>甲/乙路径 · 争用 · 检查项明细</summary>
        <ul class="mix-checks">
          <li v-for="ch in report.checks" :key="ch.id">
            <span class="pill" :class="ch.pass ? 'ok' : 'bad'">{{ ch.pass ? '通过' : '失败' }}</span>
            <span>{{ ch.name }} <em class="muted">{{ ch.detail }}</em></span>
          </li>
        </ul>
        <table class="mix-path-table">
          <thead><tr><th>路径</th><th>关键断言</th><th>结果</th></tr></thead>
          <tbody>
            <tr>
              <td>甲 · 读廊零增</td>
              <td class="mono small">ledger_delta={{ report.path_a.ledger_delta }} / admitted={{ report.path_a.refuse_frames_admitted_to_formal }} / mixed_lit_kit={{ report.path_a.mixed_read_lit_kit }}</td>
              <td><span class="pill" :class="report.path_a.pass ? 'ok' : 'bad'">{{ report.path_a.pass ? '通过' : '失败' }}</span></td>
            </tr>
            <tr>
              <td>乙 · 分列剔废留真</td>
              <td class="mono small">waste={{ report.path_b.waste_filtered_into_gallery }} / real={{ report.path_b.real_lifts_retained_in_ledger }} / waste_booked={{ report.path_b.waste_booked_as_formal }}</td>
              <td><span class="pill" :class="report.path_b.pass ? 'ok' : 'bad'">{{ report.path_b.pass ? '通过' : '失败' }}</span></td>
            </tr>
            <tr>
              <td>争用 · 同帧多路</td>
              <td class="mono small">frame={{ report.contention.contention_frame }} / gate_calls={{ report.contention.gate_calls }} / misread={{ report.contention.same_waste_read_as_formal }}</td>
              <td><span class="pill" :class="report.contention.pass ? 'ok' : 'bad'">{{ report.contention.pass ? '通过' : '失败' }}</span></td>
            </tr>
          </tbody>
        </table>
      </details>
    </section>
    `,
  });

  window.CobsquayViews = {
    LoginView,
    FeedView,
    SandboxView,
    FormalView,
    RefuseView,
    LinePerfView,
    MixReadCard,
  };
})();