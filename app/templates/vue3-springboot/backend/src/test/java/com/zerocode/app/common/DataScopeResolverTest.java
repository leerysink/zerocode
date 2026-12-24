package com.zerocode.app.common;

import com.zerocode.app.mapper.SysUserMapper;
import com.zerocode.app.security.LoginUser;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;

import java.util.List;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

/**
 * 部门数据范围的用例样板 —— {@code run_check(preset=backend_test)} 跑的就是这一层。
 *
 * <p>挑它做样板是因为这里出错不是「页面难看」而是「越权」：返回 {@code null}（不受限）与返回
 * 空集合（什么都看不到）是两个相反的语义，{@code requireVisibleDept} 又必须与列表 SQL 的
 * {@code dept_id IN (…)} 同口径，否则就会出现「列表里看不见、按 id 却能打开」的差集。
 *
 * <p>形状上的三条约定，加新用例照着走：
 * <ul>
 *   <li><b>纯单测，不起 Spring 上下文</b>——起了就要等库与 Redis，每次自检多花几十秒，
 *       而这类判定本来不需要容器；</li>
 *   <li><b>只 mock 边界</b>（{@link SysUserMapper}），算法本身照跑，不 mock 被测对象；</li>
 *   <li><b>断言写业务结论</b>，不写 getter；方法名用英文，中文留在注释里，
 *       这样构建日志里的失败锚点在任意终端编码下都读得出来。</li>
 * </ul>
 */
class DataScopeResolverTest {

    private final SysUserMapper sysUserMapper = mock(SysUserMapper.class);
    private final DataScopeResolver resolver = new DataScopeResolver(sysUserMapper);

    @AfterEach
    void clearSecurityContext() {
        // 不摘上下文，下一条用例会看见上一条的登录态，红得莫名其妙
        SecurityContextHolder.clearContext();
    }

    private void loginAs(Set<String> roles) {
        LoginUser loginUser = new LoginUser();
        loginUser.setUserId(101L);
        loginUser.setRoles(roles);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null,
                        List.of(new SimpleGrantedAuthority("demo:view"))));
    }

    @Test
    void failsClosedWhenThereIsNoLoginContext() {
        // 定时任务 / @Async 线程里没有登录态：放行等于把全量数据交出去
        assertThatThrownBy(() -> resolver.visibleDeptIds())
                .isInstanceOf(BusinessException.class)
                .hasMessageContaining("没有登录上下文");
    }

    @Test
    void superAdminIsUnrestrictedAndSkipsTheQuery() {
        loginAs(Set.of(Constants.ROLE_ADMIN));

        assertThat(resolver.visibleDeptIds()).isNull();
        // 不受限时一次库都不该碰：这是集合计算之前放行的那条支路
        verifyNoInteractions(sysUserMapper);
    }

    @Test
    void roleWithAllDataScopeIsUnrestricted() {
        loginAs(Set.of("dept_manager"));
        when(sysUserMapper.hasAllDataScope(101L)).thenReturn(1);

        assertThat(resolver.visibleDeptIds()).isNull();
    }

    @Test
    void nullFromMapperBecomesEmptySetMeaningNothingVisible() {
        loginAs(Set.of("dept_manager"));
        when(sysUserMapper.hasAllDataScope(101L)).thenReturn(0);
        when(sysUserMapper.selectVisibleDeptIds(101L)).thenReturn(null);

        // null 是「不受限」，空集合是「什么都看不到」——归一化写反就是全量泄露
        assertThat(resolver.visibleDeptIds()).isEmpty();
    }

    @Test
    void restrictedUserCannotOpenDeptOutsideItsScope() {
        loginAs(Set.of("dept_manager"));
        when(sysUserMapper.hasAllDataScope(101L)).thenReturn(0);
        when(sysUserMapper.selectVisibleDeptIds(101L)).thenReturn(List.of(7L, 8L));

        assertThatThrownBy(() -> resolver.requireVisibleDept(9L))
                .isInstanceOf(BusinessException.class)
                .satisfies(e -> assertThat(((BusinessException) e).getCode()).isEqualTo(403));

        // 未分配部门的记录对受限用户同样不可见，与列表 SQL 的 IN (…) 行为一致
        assertThatThrownBy(() -> resolver.requireVisibleDept(null))
                .isInstanceOf(BusinessException.class);
    }

    @Test
    void inScopeDeptPassesWithoutExtraQuery() {
        loginAs(Set.of("dept_manager"));
        when(sysUserMapper.hasAllDataScope(101L)).thenReturn(0);
        when(sysUserMapper.selectVisibleDeptIds(101L)).thenReturn(List.of(7L, 8L));

        resolver.requireVisibleDept(8L);

        verify(sysUserMapper).selectVisibleDeptIds(101L);
    }
}
